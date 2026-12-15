# -*- coding: utf-8 -*-
"""--selftest : 도커 없이 설정/슈퍼바이저/HTTP 를 실제로 검사한다.

가짜 자식 프로세스(python -c)를 띄워 다음을 확인한다.
  · config 로드/검증(포트 중복·필수 키·sink 타입·토큰 경고)
  · 원자적 저장 · 백업 · 탭 들여쓰기 · 실패 시 원본 유지
  · 심볼릭 링크 영속화(바인드 마운트 흉내)
  · 슈퍼바이저 기동/로그/중지/재시작/해시
  · 상태 수집(HEAD·provider 파일 수·리플레이·포트)
  · HTTP 401 · /api/ping · GET/PUT config · 422 · 로그 · 리플레이 다운로드(경로 탈출 차단) · start/stop/restart
"""

import hashlib
import json
import os
import socket as pysocket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from .Context import CTX
from .DuelProxy import DuelProxy
from .HttpApi import Handler, PanelServer
from .Server import App
from .Settings import Settings, ensure_persist_link
from .ConfigStore import ConfigError, load_config, save_config
from .ConfigSchema import validate
from .Status import collect_ping, collect_status


def _sample_config():
    return {
        "concurrencyHint": -1,
        "lobbyListingPort": 7922,
        "lobbyMaxConnections": 4,
        "roomHostingPort": 7911,
        "repos": [
            {
                "name": "scripts",
                "remote": "https://example.invalid/CardScripts",
                "path": "./sync/scripts/",
                "webhookPort": 34343,
                "webhookToken": "tok",
            }
        ],
        "banlistProvider": {
            "observedRepos": ["scripts"],
            "fileRegex": ".*\\.lflist\\.conf",
        },
        "coreProvider": {
            "observedRepos": ["scripts"],
            "fileRegex": ".*libocgcore\\.so",
            "tmpPath": "./tmp/",
            "coreType": "hornet",
            "loadPerRoom": True,
        },
        "dataProvider": {"observedRepos": ["scripts"], "fileRegex": ".*\\.cdb"},
        "logHandler": {
            "serviceSinks": {"multirole": {"type": "stdout", "properties": {}}},
            "ecSinks": {"core": {"type": "stderr", "properties": {}}},
            "roomLogging": {"enabled": False, "path": "./room-logs/"},
        },
        "replayManager": {"save": True, "path": "./replays/"},
        "scriptProvider": {"observedRepos": ["scripts"], "fileRegex": ".*\\.lua"},
    }


def _make_fixture(tmp):
    os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)
    git = os.path.join(tmp, "sync", "scripts", ".git")
    os.makedirs(os.path.join(git, "refs", "heads"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "replays"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "tmp"), exist_ok=True)
    with open(os.path.join(tmp, "replays", "test.yrpX"), "wb") as f:
        f.write(b"\x00" * 128)
    with open(os.path.join(git, "HEAD"), "w") as f:
        f.write("ref: refs/heads/master\n")
    with open(os.path.join(git, "refs", "heads", "master"), "w") as f:
        f.write("deadbeefcafe1234567890\n")
    for name in ("c123.lua", "c456.lua"):
        with open(os.path.join(tmp, "sync", "scripts", name), "w") as f:
            f.write("-- lua\n")


def _isolate(st, tmp):
    """모든 경로를 임시 폴더로 강제한다.

    ⚠ 컨테이너에서는 MR_CONFIG 등 환경변수 때문에 `Settings(base=tmp)` 만으로는
      tmp 를 쓰지 않고 **라이브 config.json** 을 가리킨다(실제로 셀프테스트가
      `concurrencyHint` 를 9 로 덮어쓴 사고가 있었다). 그래서 경로를 덮어쓴다.
    """
    st.base = tmp
    st.config_path = os.path.join(tmp, "config.json")
    st.config_persist = ""
    st.log_dir = os.path.join(tmp, "logs")
    st.log_path = os.path.join(st.log_dir, "multirole.log")
    st.auth_path = os.path.join(tmp, "auth.json")
    st.front_json = os.path.join(tmp, "front.json")
    os.makedirs(st.log_dir, exist_ok=True)
    return st


def _file_hash(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def selftest():
    checks = []

    def check(name, cond, detail=""):
        checks.append((name, bool(cond), detail))

    tmp = tempfile.mkdtemp(prefix="mrweb-selftest-")
    _make_fixture(tmp)
    sample = _sample_config()
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(sample, f, indent="\t")

    st = Settings(base=tmp)

    # 라이브 config 지문(컨테이너에서 실행해도 손대지 않았는지 마지막에 확인)
    def _under(path, base):
        try:
            return os.path.commonpath(
                [os.path.realpath(path), os.path.realpath(base)]
            ) == os.path.realpath(base)
        except ValueError:
            return False

    _live = st.real_config()
    _live_hash = None
    if _live and os.path.isfile(_live) and not _under(_live, tmp):
        _live_hash = _file_hash(_live)
    _isolate(st, tmp)
    st.bin = sys.executable
    st.args = [
        "-c",
        "import time,sys\nprint('selftest-child-ready', flush=True)\nwhile True: time.sleep(0.5)",
    ]
    st.token = "secret-token"
    st.restart_delay = 0.5

    app = App(st)
    CTX.bind(app)
    app.sup.echo = False  # 검사 결과 출력을 깔끔하게

    # -- config ---------------------------------------------------------- #
    cfg = load_config(st)
    check("config.load", cfg["roomHostingPort"] == 7911)
    errors, _w = validate(cfg)
    check("config.validate.ok", not errors, "; ".join(errors))

    bad = json.loads(json.dumps(cfg))
    bad["repos"][0]["webhookPort"] = 7922
    errors, _ = validate(bad)
    check("config.validate.port-clash", bool(errors), str(errors[:2]))

    # -- 관리자 계정 (AuthStore) ------------------------------------------ #
    from .AuthStore import AuthStore

    as_path = os.path.join(tmp, "auth.json")
    store = AuthStore(as_path)
    check("auth.empty", not store.exists())
    check(
        "auth.create",
        store.create("admin", "pw1234") is None
        and store.exists()
        and store.data.get("id") == "admin"
        and "pw1234" not in json.dumps(store.data),
    )
    ok1, _ = store.check("admin", "pw1234")
    ok2, _ = store.check("admin", "wrong")
    check("auth.check", ok1 and not ok2)
    sess = store.issue()
    check(
        "auth.session", store.verify_session(sess) and not store.verify_session("a.b.c")
    )
    check(
        "auth.password-change",
        store.change_password("pw1234", "newpass") is None
        and store.check("admin", "newpass")[0]
        and not store.check("admin", "pw1234")[0],
    )
    for _ in range(5):
        store.note_fail("1.2.3.4")
    check("auth.lockout", store.locked("1.2.3.4") > 0)
    store.clear_fails("1.2.3.4")
    check("auth.unlock", store.locked("1.2.3.4") == 0)
    store.reset()
    check("auth.reset", not store.exists())

    # -- 저장소 갱신 결과 (GitSync) --------------------------------------- #
    from .GitSync import SyncState, files_by_mtime, git_log_lines, read_head, sync_all

    repo_dir = os.path.join(tmp, "sync", "scripts")
    check("sync.read-head", read_head(repo_dir) == "deadbeefcafe1234567890")

    state_path = os.path.join(tmp, "sync.json")
    state = SyncState(state_path)
    state.set(
        {
            "name": "scripts",
            "ok": True,
            "changed": True,
            "from": "aaaaaaa",
            "to": "bbbbbbb",
            "commitCount": 2,
            "commits": [{"hash": "a1b2c3d", "subject": "x"}],
            "fileCount": 1,
            "files": [{"status": "M", "path": "c123.lua"}],
            "at": "2026-01-01 00:00:00",
            "durationMs": 5,
            "error": None,
        }
    )
    state.add_history({"at": "t", "total": 1, "changed": 1, "failed": 0, "repos": []})
    state.save()
    again = SyncState(state_path)
    got = again.get("scripts") or {}
    check(
        "sync.state-roundtrip",
        got.get("from") == "aaaaaaa"
        and got.get("commitCount") == 2
        and (again.last_all() or {}).get("changed") == 1,
    )

    sample_log = [
        "[a] [Service:GitRepository] [Level:Info] Webhook triggered.",
        "[a] [Service:GitRepository] [Level:Error] Exception occurred while updating repo: boom",
        "[a] [Service:Other] [Level:Info] ignored",
    ]
    picked = git_log_lines(sample_log)
    check(
        "sync.log-parse",
        len(picked) == 2 and picked[1]["error"] and "boom" in picked[1]["text"],
    )

    # 로그 창이 **줄 중간**에서 시작하면 앞 조각은 버린다(순서 뒤섞임 방지)
    from .GitSync import _read_log_since

    bound = os.path.join(tmp, "logs", "boundary.log")
    first = "[a] [Service:GitRepository] [Level:Info] Finished updating.\n"
    with open(bound, "w", encoding="utf-8") as f:
        f.write(first)
    mid = len(first) - len("updating.\n")
    with open(bound, "a", encoding="utf-8") as f:
        f.write("[b] [Service:GitRepository] [Level:Info] Webhook triggered.\n")
    window = git_log_lines(_read_log_since(bound, mid))
    check(
        "sync.log-boundary",
        len(window) == 1 and "Webhook triggered" in window[0]["text"],
        str(window),
    )

    # 첫 'Webhook triggered.' 이전 줄은 잔여분으로 보고 버린다 + 중복 제거
    stale = [
        "[a] [Service:GitRepository] [Level:Info] Finished updating.",
        "[a] [Service:GitRepository] [Level:Info] Webhook triggered.",
        "[a] [Service:GitRepository] [Level:Info] Webhook triggered.",
        "[a] [Service:GitRepository] [Level:Info] Finished updating.",
    ]
    got = git_log_lines(stale)
    check(
        "sync.log-order",
        len(got) == 2
        and got[0]["text"] == "Webhook triggered."
        and got[1]["text"] == "Finished updating.",
        str([x["text"] for x in got]),
    )

    changed_files, changed_total = files_by_mtime(repo_dir, 0)
    check(
        "sync.mtime-files",
        changed_total >= 2
        and bool(changed_files)
        and changed_files[0]["status"] == "M",
    )

    fail_cfg = {
        "repos": [
            {
                "name": "scripts",
                "path": "./sync/scripts/",
                "webhookPort": 1,
                "webhookToken": "t",
            }
        ]
    }
    fail_out = sync_all(st, fail_cfg, SyncState(os.path.join(tmp, "sync2.json")))
    check(
        "sync.failure-reported",
        fail_out["summary"]["failed"] == 1
        and fail_out["results"][0]["ok"] is False
        and "웹훅" in (fail_out["results"][0]["error"] or ""),
    )

    # -- 방 이름/규칙 파서 (RoomSpec) ------------------------------------- #
    from . import RoomSpec

    base = st.effective_room()
    spec = RoomSpec.parse("MTG", base)
    check("room.name", spec["name"] == "MTG" and spec["password"] == "", spec["name"])

    spec = RoomSpec.parse("mtg#1234", base)
    check("room.password", spec["name"] == "mtg" and spec["password"] == "1234")

    spec = RoomSpec.parse("m#1#l=4000,t=300", base)
    check(
        "room.options",
        spec["opts"]["lp"] == 4000
        and spec["opts"]["time"] == 300
        and not spec["warnings"],
        str(spec["opts"]),
    )

    spec = RoomSpec.parse("#lp=4000", base)
    check(
        "room.option-only",
        spec["name"] == base["default_room"] and spec["opts"]["lp"] == 4000,
    )

    spec = RoomSpec.parse("공개", base)
    check("room.alias", spec["name"] == base["default_room"])

    spec = RoomSpec.parse("a b  c", base)
    check("room.spaces", spec["name"] == "a_b_c", spec["name"])

    spec = RoomSpec.parse("x" * 30, base)
    check("room.truncate", len(spec["name"]) == RoomSpec.MAX_NAME_CHARS)

    spec = RoomSpec.parse("m#1#m=50-55", base)
    check(
        "room.range",
        spec["opts"]["main_min"] == 50 and spec["opts"]["main_max"] == 55,
        str(spec["opts"]),
    )

    spec = RoomSpec.parse("m#1#zz=1", base)
    check(
        "room.bad-option",
        any("zz" in w for w in spec["warnings"]),
        str(spec["warnings"]),
    )

    spec = RoomSpec.parse("mtg#lp=4000", base)
    check(
        "room.notes",
        "LP4000" in spec["notes"] and spec["notes"].startswith("mtg"),
        spec["notes"],
    )

    spec = RoomSpec.parse("mtg#1#l=4000,t=300", base)
    check(
        "room.short-keys",
        spec["opts"]["lp"] == 4000
        and spec["opts"]["time"] == 300
        and not spec["warnings"],
        str(spec["warnings"]),
    )

    spec = RoomSpec.parse("m#1#r=4", base)
    pkt = RoomSpec.build_create_game(spec, 4043399681, (41, 0), (11, 0))
    check(
        "room.mr-flags",
        struct.unpack("<I", pkt[3 + 44 : 3 + 48])[0] == RoomSpec.MR_FLAGS[4] != 0
        and pkt[3 + 6] == 4,
        hex(RoomSpec.MR_FLAGS[4]),
    )

    spec = RoomSpec.parse("m#1#mode=any", base)
    check(
        "room.mode-any",
        spec["opts"]["mode"] == "any" and not spec["warnings"],
        str(spec["warnings"]),
    )

    create = RoomSpec.build_create_game(spec, 4043399681, (41, 0), (11, 0))
    join = RoomSpec.build_join(7, "pw", (41, 0), (11, 0))
    check(
        "room.packets",
        len(create) == 351
        and len(join) == 55
        and struct.unpack("<H", create[:2])[0] == 349
        and struct.unpack("<H", join[:2])[0] == 53,
        "create=%d join=%d" % (len(create), len(join)),
    )

    # 예전 버그 재현 방지: <select> 가 보내는 문자열("3")도 저장돼야 한다
    st.save_room_overrides(
        {"best": "3", "mr": "4", "lp": "5000", "banlist": "OCG.lflist.conf|2023.10 OCG"}
    )
    eff2 = st.effective_room()
    check(
        "room.coerce",
        eff2["best"] == 3
        and eff2["mr"] == 4
        and eff2["lp"] == 5000
        and eff2["banlist"].startswith("OCG"),
        str(st.room_overrides),
    )
    st.save_room_overrides({})

    # 금지/제한 목록 해시 (Multirole BanlistParser 와 같은 알고리즘)
    from . import Banlists

    sample = os.path.join(tmp, "sample.lflist.conf")
    with open(sample, "w", encoding="utf-8") as fh:
        fh.write("!2023.10 OCG\n49033797 0\n14558127 1\n23434538 2\n")
    secs = Banlists.parse_sections(sample)
    expect = Banlists.BANLIST_HASH_MAGIC
    for code, cnt in ((49033797, 0), (14558127, 1), (23434538, 2)):
        expect = Banlists._salt(expect, code, cnt)
    check(
        "room.banlist-hash",
        len(secs) == 1 and secs[0]["hash"] == expect and secs[0]["cards"] == 3,
        str(secs),
    )

    saved = st.save_room_overrides({"lp": 4000, "default_room": "pub"})
    eff = st.effective_room()
    st.load_room_overrides()
    check(
        "room.persist",
        saved.get("lp") == 4000
        and eff["lp"] == 4000
        and eff["default_room"] == "pub"
        and st.effective_room()["lp"] == 4000
        and os.path.isfile(st.front_json),
    )
    st.save_room_overrides({})

    bad2 = json.loads(json.dumps(cfg))
    del bad2["lobbyMaxConnections"]
    errors, _ = validate(bad2)
    check(
        "config.validate.missing-key", any("lobbyMaxConnections" in e for e in errors)
    )

    bad3 = json.loads(json.dumps(cfg))
    bad3["coreProvider"]["coreType"] = "bogus"
    errors, _ = validate(bad3)
    check("config.validate.core-type", bool(errors))

    bad4 = json.loads(json.dumps(cfg))
    bad4["logHandler"]["serviceSinks"]["multirole"] = {"type": "file", "properties": {}}
    errors, _ = validate(bad4)
    check("config.validate.file-sink", any("properties.path" in e for e in errors))

    warn_cfg = json.loads(json.dumps(cfg))
    warn_cfg["repos"][0]["webhookToken"] = "<change_this>"
    _e, w = validate(warn_cfg)
    check("config.validate.token-warning", any("change_this" in x for x in w), str(w))

    changed = json.loads(json.dumps(cfg))
    changed["concurrencyHint"] = 4
    save_config(st, changed)
    check("config.save.applied", load_config(st)["concurrencyHint"] == 4)
    baks = [f for f in os.listdir(tmp) if f.startswith("config.json.bak-")]
    check("config.save.backup", len(baks) == 1, str(baks))
    check("config.save.tmp-gone", not os.path.exists(cfg_path + ".tmp"))
    with open(cfg_path, "r", encoding="utf-8") as f:
        check("config.save.tab-indent", '\n\t"concurrencyHint"' in f.read())

    try:
        save_config(st, {"concurrencyHint": 1})
        check("config.save.rejects-invalid", False)
    except ConfigError:
        check("config.save.rejects-invalid", True)
    check("config.save.keeps-original", load_config(st)["concurrencyHint"] == 4)

    # -- 영속화 심볼릭 링크 ------------------------------------------------ #
    persist_dir = os.path.join(tmp, "mounted")
    os.makedirs(persist_dir, exist_ok=True)
    st.config_persist = os.path.join(persist_dir, "config.json")
    ok = ensure_persist_link(st)
    check(
        "persist.link-created",
        ok
        and os.path.islink(st.config_path)
        and os.path.realpath(st.config_path) == os.path.realpath(st.config_persist),
        "link=%s real=%s" % (os.path.islink(st.config_path), st.real_config()),
    )
    c3 = load_config(st)
    c3["concurrencyHint"] = 9
    save_config(st, c3)
    with open(st.config_persist, "r", encoding="utf-8") as f:
        check("persist.write-through", json.load(f)["concurrencyHint"] == 9)
    check("persist.link-kept", os.path.islink(st.config_path))
    check(
        "persist.backup-in-mount",
        any(x.startswith("config.json.bak-") for x in os.listdir(persist_dir)),
    )
    st.config_persist = ""

    # -- supervisor ------------------------------------------------------ #
    ok = app.sup.start()
    time.sleep(1.2)
    check(
        "supervisor.start",
        ok and app.sup.is_running(),
        "pid=%s" % (app.sup.proc.pid if app.sup.proc else None),
    )
    check(
        "supervisor.log-pumped",
        any("selftest-child-ready" in l for l in app.sup.tail(50)),
    )
    check(
        "supervisor.log-file",
        os.path.exists(st.log_path) and os.path.getsize(st.log_path) > 0,
    )
    check("supervisor.running-hash", bool(app.sup.running_hash))

    app.sup.stop(graceful=True)
    time.sleep(0.4)
    check("supervisor.stop", not app.sup.is_running())

    app.sup.want = True
    app.sup.start()
    time.sleep(0.8)
    check("supervisor.restart", app.sup.is_running())
    check("supervisor.uptime", app.sup.uptime() >= 0)

    c2 = load_config(st)
    c2["concurrencyHint"] = 8
    save_config(st, c2)

    # -- status ---------------------------------------------------------- #
    stt = collect_status(st, app.sup)
    check("status.process", stt["process"]["running"] is True)
    check(
        "status.config.pending",
        stt["config"]["pendingRestart"] is True,
        str(stt["config"]),
    )
    ping = collect_ping(st, app.sup)
    check(
        "ping.light",
        ping["process"]["running"] is True and "repos" not in ping,
        str(list(ping.keys())),
    )
    check(
        "status.repos.head",
        stt["repos"][0]["head"] == "deadbeefcafe",
        str(stt["repos"][0]),
    )
    check(
        "status.providers.scripts",
        any(
            p["name"] == "scriptProvider" and p["files"] == 2 for p in stt["providers"]
        ),
        str(stt["providers"]),
    )
    check(
        "status.replays",
        stt["replays"]["count"] == 1 and stt["replays"]["latest"] == "test.yrpX",
    )
    check(
        "status.ports.listening",
        isinstance(stt["ports"], list) and len(stt["ports"]) == 2,
    )

    # -- duel proxy (0x17 제거) ------------------------------------------- #
    received = []
    fake = pysocket.socket(pysocket.AF_INET, pysocket.SOCK_STREAM)
    fake.setsockopt(pysocket.SOL_SOCKET, pysocket.SO_REUSEADDR, 1)
    fake.bind(("127.0.0.1", 0))
    fake.listen(4)
    fake_port = fake.getsockname()[1]

    def fake_accept():
        try:
            conn, _addr = fake.accept()
            while True:
                d = conn.recv(4096)
                if not d:
                    break
                received.append(d)
                conn.sendall(b"HELLO")
            conn.close()
        except OSError:
            pass

    threading.Thread(target=fake_accept, daemon=True).start()

    st.proxy_target_host = "127.0.0.1"
    st.proxy_target_port = fake_port
    proxy = DuelProxy(st, app.sup.log)
    started = proxy.start(port=0)
    check("proxy.start", started and proxy.port > 0, "port=%s" % proxy.port)

    def frame(t, body):
        # Multirole 규약: 길이 필드 = body+1, 실제 바이트 = 필드+2
        return struct.pack("<H", len(body) + 1) + bytes([t]) + body

    cli = pysocket.create_connection(("127.0.0.1", proxy.port), timeout=5)
    cli.sendall(frame(0x17, b"\x00\x00\x00\x00"))  # 버려져야 함
    cli.sendall(frame(0x10, "Hellz".encode("utf-16-le") + b"\x00\x00"))  # 통과해야 함
    time.sleep(0.5)
    cli.settimeout(2)
    got = b""
    try:
        got = cli.recv(64)
    except OSError:
        pass
    cli.close()
    proxy.stop()
    try:
        fake.close()
    except OSError:
        pass
    upstream = b"".join(received)
    check("proxy.drop-0x17", proxy.dropped == 1, "dropped=%d" % proxy.dropped)
    check(
        "proxy.pass-only-player-info",
        len(upstream) == 15 and upstream[2] == 0x10,
        upstream.hex(),
    )
    check("proxy.relay-back", got == b"HELLO", got[:16])
    # -- http ------------------------------------------------------------ #
    httpd = PanelServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
    ).start()
    base = "http://127.0.0.1:%d" % port

    def call(method, path, body=None, token="secret-token"):
        data = None
        hdrs = {}
        if token:
            hdrs["Cookie"] = "mr_auth=" + token
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        for attempt in (1, 2, 3):
            req = urllib.request.Request(
                base + path, data=data, headers=hdrs, method=method
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()
            except Exception as exc:  # Windows 에서 간혹 나는 RST 대비
                if attempt == 3:
                    return -1, repr(exc).encode()
                time.sleep(0.3)

    code, body = call("GET", "/api/health", token=None)
    check("http.health", code == 200 and b'"ok"' in body)

    code, _ = call("GET", "/api/status", token=None)
    check("http.auth-required", code == 401)

    code, body = call("GET", "/api/ping")
    check("http.ping", code == 200 and b'"running"' in body and b'"repos"' not in body)

    code, body = call("GET", "/api/config")
    check("http.get-config", code == 200 and b"webhookToken" in body)
    check("http.docs", b"concurrencyHint" in body and "자동".encode("utf-8") in body)

    code, body = call("GET", "/")
    check("http.index", code == 200 and b"<html" in body.lower())
    check(
        "http.index-inlined",
        b'<script src="/js/' not in body and b"MR.state" in body,
        str(len(body)),
    )
    code, body = call("GET", "/?raw=1")
    check("http.index-raw", code == 200 and b'<script src="/js/Util.js"' in body)
    code, body = call("GET", "/app.css")
    check("http.static-css", code == 200 and b"{" in body)
    code, body = call("GET", "/js/App.js")
    check("http.static-js", code == 200 and b"MR" in body)
    code, body = call("GET", "/js/BotPanel.js")
    check("http.static-bot-panel", code == 200 and b"botPanel" in body)
    code, _ = call("GET", "/js/../../webui.py")
    check("http.static-traversal", code in (404, 400))

    code, body = call("PUT", "/api/config", changed)
    check(
        "http.put-config",
        code == 200 and b'"ok"' in body,
        body[:120].decode("utf-8", "replace"),
    )

    bad = json.loads(json.dumps(changed))
    bad["repos"][0]["webhookPort"] = 0
    code, body = call("PUT", "/api/config", bad)
    check("http.put-invalid", code == 422 and b"webhookPort" in body)

    code, body = call("GET", "/api/logs?tail=10")
    check("http.logs", code == 200 and b"selftest-child-ready" in body)

    code, body = call("GET", "/api/replays")
    check("http.replays", code == 200 and b"test.yrpX" in body)

    code, body = call("GET", "/api/replay?name=../config.json")
    check("http.replay-traversal-blocked", code == 404)

    code, body = call("GET", "/api/replay?name=test.yrpX")
    check("http.replay-download", code == 200 and len(body) == 128)

    code, body = call("GET", "/api/front")
    check(
        "http.front-get",
        code == 200 and b'"default_room"' in body and b'"docs"' in body,
    )

    code, body = call(
        "PUT", "/api/front", {"room": {"lp": 5000, "default_room": "zzz"}}
    )
    check(
        "http.front-put",
        code == 200 and b'"ok"' in body,
        body[:160].decode("utf-8", "replace"),
    )

    code, body = call("GET", "/api/front")
    check("http.front-applied", b'"lp": 5000' in body or b'"lp":5000' in body)

    code, body = call("PUT", "/api/front", {"nope": 1})
    check("http.front-invalid", code == 400)

    code, body = call("POST", "/api/sync", {"name": "nope"})
    check("http.sync-unknown", code == 404)

    fast = json.loads(json.dumps(changed))
    fast["repos"][0]["webhookPort"] = 1  # 닫힌 포트 → 즉시 연결 거부
    call("PUT", "/api/config", fast)
    code, body = call("POST", "/api/sync", {})
    data = json.loads(body.decode("utf-8", "replace") or "{}")
    check(
        "http.sync-all",
        code == 200
        and data.get("all") is True
        and data["summary"]["total"] == 1
        and data["summary"]["failed"] == 1
        and data["results"][0]["name"] == "scripts",
        body[:160].decode("utf-8", "replace"),
    )
    check("http.sync-state-saved", os.path.exists(os.path.join(tmp, "sync.json")))

    code, body = call("GET", "/api/status")
    check("http.status-last-sync", b"lastSync" in body and b"lastAll" in body)

    code, _ = call("POST", "/api/start")
    check("http.start", code == 200)
    code, _ = call("POST", "/api/stop")
    check("http.stop", code == 200)
    time.sleep(1.0)
    check("http.stop-effective", not app.sup.is_running())
    code, _ = call("POST", "/api/restart")
    check("http.restart", code == 200)
    time.sleep(1.5)
    check("http.restart-effective", app.sup.is_running())

    # -- 봇 목록 --------------------------------------------------------- #
    from .Bots import build_view as build_bots

    view = build_bots(
        "raisemoon",
        "Raisemoon",
        True,
        {
            "bots": [
                {
                    "room": 2,
                    "deck": "Tearlaments",
                    "name": "Tearlaments",
                    "pid": 163,
                    "alive": True,
                    "uptime": 3477,
                    "log": "/bot/logs/room2.log",
                }
            ],
            "decks": 53,
            "max": 2,
            "windbot": True,
        },
        ["raisemoon", "Tearlaments", "ABC"],
        [
            {"id": 2, "notes": "b:Tearlaments", "started": False, "users": ["A", "B"]},
            {"id": 3, "notes": "b", "started": True, "users": ["A"]},
        ],
    )
    check(
        "bots.view",
        len(view["running"]) == 1
        and view["running"][0]["uptimeText"] == "57분 57초"
        and view["rooms"][0]["free"] is False
        and view["rooms"][1]["free"] is True
        and [d["name"] for d in view["decks"]] == ["ABC", "Tearlaments", "raisemoon"]
        and view["decks"][1]["running"] == 1,
        json.dumps(view, ensure_ascii=False)[:220],
    )

    cat = build_bots(
        "raisemoon",
        "Raisemoon",
        True,
        {},
        ["Tearlaments", "Rank V", "Unknown-Deck"],
        [],
    )
    by = dict((x["deck"], x) for x in cat["catalog"])
    check(
        "bots.catalog",
        by["Tearlaments"]["name"] == "티아라멘츠"
        and by["Tearlaments"]["difficulty"] == "어려움"
        and by["Rank V"]["space"] is True
        and by["Rank V"]["call"] == "b:Rank V"
        and by["Unknown-Deck"]["known"] is False
        and by["Unknown-Deck"]["name"] == "—"
        and [x["deck"] for x in cat["catalog"]]
        == ["Rank V", "Tearlaments", "Unknown-Deck"],
        json.dumps(cat["catalog"], ensure_ascii=False)[:220],
    )

    # -- 유령 방 판정 ----------------------------------------------------- #
    from .GhostRooms import classify, GhostReaper

    seen = {}
    res = classify([1, 2, 3, 4], {1: 2, 2: 1, 3: 0}, {2: "raisemoon"}, seen, 1000.0, 90)
    check(
        "ghost.classify",
        res["ghost"] == [] and res["alive"] == [1, 2] and res["unknown"] == [3, 4],
        json.dumps(res),
    )
    ever = {1}
    res2 = classify(
        [1, 2, 3, 4], {1: 2, 2: 1, 3: 0}, {2: "raisemoon"}, seen, 1091.0, 90, ever
    )
    # room 2 는 사람을 본 적이 없어(ever 미포함) 자동 정리 대상이 아니다
    check(
        "ghost.no-human-seen",
        res2["ghost"] == [] and res2["unknown"] == [3, 4],
        json.dumps(res2),
    )
    ever.add(2)
    res3 = classify(
        [1, 2, 3, 4], {1: 2, 2: 1, 3: 0}, {2: "raisemoon"}, seen, 1091.0, 90, ever
    )
    check(
        "ghost.after-timeout",
        res3["ghost"] == [2] and res3["alive"] == [1],
        json.dumps(res3),
    )
    res4 = classify([1, 2], {1: 2, 2: 2}, {2: "raisemoon"}, {}, 2000.0, 90)
    check("ghost.human-present", res4["ghost"] == [], json.dumps(res4))

    class _GhostApp(object):
        class front(object):
            @staticmethod
            def kick_room(rid):
                return 2

    class _GhostSt(object):
        bot_enabled = False
        bot_url = "http://127.0.0.1:1"
        list_port = 1

    gr = GhostReaper(_GhostSt(), _GhostApp(), lambda m: None)
    out = gr.close_room(7, why="test")
    check(
        "ghost.close-room",
        out["kicked"] == 2
        and out["room"] == 7
        and gr.history
        and gr.history[-1]["why"] == "test",
        json.dumps(out),
    )

    # 로비(7922)가 없는 테스트 환경에서는 502 가 정상 → 200 이면 ghost 필드까지 확인
    # -- 접속 이력 / 별칭 IP ---------------------------------------------- #
    from .AccessLog import AccessLog

    acc = AccessLog(st)
    acc.write("connect", ip="114.200.216.10", pseudo="127.0.1.7")
    acc.write("join", ip="114.200.216.10", pseudo="127.0.1.7", room=3, name="ComicLO")
    acc.write("close", ip="10.0.0.9", pseudo="127.0.2.3", room=4, why="client-fin")
    got = acc.tail(10)
    check(
        "access.roundtrip",
        len(got) == 3 and got[-1]["ev"] == "close" and got[-1]["why"] == "client-fin",
        json.dumps(got, ensure_ascii=False)[:200],
    )
    check(
        "access.filter",
        len(acc.tail(10, ip="10.0.0.9")) == 1 and len(acc.tail(10, room=3)) == 1,
        "",
    )
    acc.max_bytes = 1  # 회전 유도
    acc.write("connect", ip="1.2.3.4", pseudo="127.0.3.3")
    check("access.rotate", len(acc._rotated()) >= 1, str(acc._rotated()))

    from .MercuryFront import MercuryFront as _MF

    class _IpSt(object):
        bot_enabled = False
        bot_deck = "raisemoon"
        bot_url = "http://127.0.0.1:1"

    mf2 = _MF(_IpSt(), lambda m: None)
    p1 = mf2.pseudo_ip("114.200.216.10")
    p2 = mf2.pseudo_ip("114.200.216.10")
    p3 = mf2.pseudo_ip("192.168.0.50")
    check(
        "front.pseudo",
        p1 == p2 and p1 != p3 and p1.startswith("127.0.") and p1 != "127.0.0.1",
        "%s %s %s" % (p1, p2, p3),
    )

    from .MercuryFront import _send as mf_send

    try:
        s1, s2 = pysocket.socketpair()
        mf_send(s1, b"hello", 1.0)
        ok_send = s2.recv(5) == b"hello"
        s1.close()
        try:
            mf_send(s1, b"x", 0.2)
            closed_ok = False
        except OSError:
            closed_ok = True
        s2.close()
        check("front.send-guard", ok_send and closed_ok)
    except OSError as exc:
        check("front.send-guard", False, str(exc))

    # 로그는 큐로 넘기고 파일 IO 는 전용 스레드가 한다(네트워크 스레드가 디스크에 막히지 않게)
    from .LogWriter import LogWriter

    lw = LogWriter(st)
    for i in range(50):
        lw.write("selftest-log-%d" % i)
    time.sleep(0.6)
    check(
        "log.async",
        any("selftest-log-49" in x for x in lw.tail(100)),
        str(lw.tail(3))[:160],
    )

    # -- 계정 백업 --------------------------------------------------------- #
    from .AuthBackup import AuthBackup

    with open(st.auth_path, "w", encoding="utf-8") as f:  # 픽스처에는 계정 파일이 없다
        f.write(
            json.dumps(
                {
                    "version": 1,
                    "id": "t",
                    "hash": "00" * 32,
                    "salt": "11" * 16,
                    "iterations": 1000,
                    "secret": "22" * 32,
                }
            )
        )
    ab = AuthBackup(st)
    r1 = ab.backup("selftest")
    items = ab.list()
    check(
        "auth.backup",
        r1.get("ok") and items and items[0]["name"].startswith("auth-"),
        json.dumps(r1, ensure_ascii=False)[:160],
    )

    ab.keep = 2
    time.sleep(1.1)  # 파일명 초 단위 구분
    ab.backup("selftest2")
    time.sleep(1.1)
    ab.backup("selftest3")
    check(
        "auth.backup-rotate", len(ab.list()) <= 2, str([x["name"] for x in ab.list()])
    )

    # 역방향 프록시(HTTPS) 대응: Secure 쿠키 옵션 + X-Forwarded-For
    from .Auth import session_cookie_headers as _sch, login_cookie_headers as _lch

    check(
        "http.secure-cookie-flag",
        "; Secure" in _sch("v", 60, secure=True)["Set-Cookie"]
        and "; Secure" in _lch("t", secure=True)["Set-Cookie"]
        and "; Secure" not in _sch("v", 60)["Set-Cookie"],
        "",
    )

    import http.client as _hc

    try:
        conn = _hc.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request(
            "POST",
            "/api/login",
            body=urllib.parse.urlencode({"id": "admin", "pw": "wrong"}),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "203.0.113.9",
            },
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        check(
            "http.forwarded-ip",
            resp.status in (400, 401, 403, 429),
            "status=%s" % resp.status,
        )
    except OSError as exc:
        check("http.forwarded-ip", False, str(exc))

    # -- 카드 cdb 검색/변경 감지 ------------------------------------------ #
    import sqlite3 as _sq

    from .Cards import CardIndex

    cdb_dir = os.path.join(tmp, "sync", "databases")
    os.makedirs(cdb_dir, exist_ok=True)
    db = os.path.join(cdb_dir, "cards.cdb")

    def _mk_cdb(path, rows):
        con = _sq.connect(path)
        con.execute(
            "CREATE TABLE IF NOT EXISTS datas(id INTEGER PRIMARY KEY, ot, alias, setcode,"
            " type, atk, def, level, race, attribute)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS texts(id INTEGER PRIMARY KEY, name, desc,"
            " str1, str2, str3, str4, str5)"
        )
        for cid, name, desc, atk in rows:
            con.execute(
                "INSERT OR REPLACE INTO datas VALUES (?,0,0,0,1,?,0,4,2,0x20)",
                (cid, atk),
            )
            con.execute(
                "INSERT OR REPLACE INTO texts VALUES (?,?,?,'','','','','')",
                (cid, name, desc),
            )
        con.commit()
        con.close()

    _mk_cdb(
        db,
        [
            (100, "Hello Dragon", "테스트용 카드", 2000),
            (200, "World Phoenix", "또 다른 카드", 3000),
        ],
    )

    class _CSt(object):
        base = tmp
        auth_path = os.path.join(tmp, "auth.json")

    ci = CardIndex(_CSt())
    found = ci.search("hello", 10)
    by_id = ci.get(100)
    check(
        "cards.search",
        len(found) == 1
        and found[0]["id"] == 100
        and by_id
        and by_id["name"] == "Hello Dragon"
        and by_id["atk"] == 2000,
        str(found)[:160],
    )

    # 한국어 이름/설명 병합 + 한국어 검색
    import gzip as _gz

    ko_file = os.path.join(tmp, "cards-ko.json.gz")
    with _gz.open(ko_file, "wt", encoding="utf-8") as _f:
        json.dump(
            {"100": ["헬로 드래곤", "테스트용 카드 설명"]}, _f, ensure_ascii=False
        )
    ci_ko = CardIndex(_CSt(), ko_path=ko_file)
    ko_hit = ci_ko.query(q="헬로")
    ko_by_id = ci_ko.get(100)
    check(
        "cards.korean",
        ko_hit["total"] == 1
        and ko_hit["items"][0]["id"] == 100
        and ko_hit["items"][0]["name_ko"] == "헬로 드래곤"
        and ko_by_id.get("desc_ko") == "테스트용 카드 설명",
        str(ko_hit["items"][:1])[:180],
    )

    # 필터·정렬·페이지네이션
    f_all = ci.query(q="", limit=2, offset=0)
    f_atk = ci.query(q="", atk_min="1600", limit=10)
    f_sort = ci.query(q="", sort="atk", limit=10)
    f_attr = ci.query(q="", attr="0x20", kind="monster", limit=10)
    check(
        "cards.filter-paging",
        f_all["total"] == 2
        and len(f_all["items"]) == 2
        and f_atk["total"] == 2
        and f_attr["total"] == 2
        and [x["id"] for x in f_sort["items"]][:2] == [200, 100],
        json.dumps(
            {
                "all": f_all["total"],
                "atk": f_atk["total"],
                "order": [x["id"] for x in f_sort["items"]],
            }
        ),
    )
    from .Cards import kind_text as _kind_text

    check(
        "cards.kind-text",
        _kind_text(0x1 | 0x20) == "효과 몬스터"
        and _kind_text(0x2 | 0x10000) == "속공 마법"
        and _kind_text(0x4) == "일반 함정"
        and _kind_text(0x1 | 0x4000000) == "링크 몬스터",
        _kind_text(0x4),
    )

    s1 = ci.snapshot("t1")
    _mk_cdb(
        db,
        [
            (100, "Hello Dragon", "테스트용 카드", 2000),
            (200, "World Phoenix", "또 다른 카드", 3000),
            (300, "New Card", "갱신으로 추가됨", 1500),
        ],
    )
    s2 = ci.snapshot("t2")
    ch = ci.changes()
    check(
        "cards.snapshot-diff",
        s1["result"]["first"] is True
        and s2["result"]["counts"]["added"] == 1
        and s2["result"]["counts"]["total"] == 3
        and ch["counts"]["added"] == 1,
        json.dumps(s2["result"]["counts"]),
    )

    code, body = call("GET", "/api/cards?q=hello")
    cd = json.loads(body.decode("utf-8", "replace") or "{}")
    check(
        "http.cards",
        code == 200 and isinstance(cd.get("items"), list),
        body[:120].decode("utf-8", "replace"),
    )
    code2, body2 = call("GET", "/api/cards?limit=1&sort=atk")
    cd2 = json.loads(body2.decode("utf-8", "replace") or "{}")
    code3, body3 = call("GET", "/api/cards/meta")
    md = json.loads(body3.decode("utf-8", "replace") or "{}")
    check(
        "http.cards-query",
        code2 == 200
        and cd2.get("total") == 3
        and len(cd2.get("items", [])) == 1
        and cd2["items"][0]["id"] == 200
        and code3 == 200
        and md.get("total", 0) >= 3,
        body2[:160].decode("utf-8", "replace"),
    )

    # -- LAN 비밀번호 칸 금제 키 (n / n=...) ------------------------------- #
    from .RoomSpec import parse as _parse_room

    base_room = {
        "default_room": "lobby",
        "lp": 8000,
        "hand": 5,
        "draw": 1,
        "time": 500,
        "best": 3,
        "mr": 5,
        "mode": "pre",
        "main_min": 40,
        "main_max": 60,
        "extra_min": 0,
        "extra_max": 15,
        "side_min": 0,
        "side_max": 15,
        "tag": 0,
        "banlist": "OCG.lflist.conf|2026.10 OCG",
        "nocheck": 0,
    }
    r_plain = _parse_room("duel", base_room)
    r_n = _parse_room("duel#n", base_room)
    r_n2 = _parse_room("duel#n=none#l=4000", base_room)
    r_sel = _parse_room("duel#n=2026.10", base_room)
    check(
        "room.banlist-n",
        r_plain["opts"]["banlist"] == base_room["banlist"]
        and r_n["opts"]["banlist"] == ""
        and r_n["password"] == ""
        and r_n2["opts"]["banlist"] == ""
        and r_n2["opts"]["lp"] == 4000
        and r_sel["opts"]["banlist"] == "2026.10"
        and "금제N/A" in r_n["notes"],
        json.dumps(
            {
                "plain": r_plain["opts"]["banlist"],
                "n": r_n["notes"],
                "sel": r_sel["opts"]["banlist"],
            },
            ensure_ascii=False,
        )[:200],
    )

    code, body = call("GET", "/api/auth/backups")
    ab_body = json.loads(body.decode("utf-8", "replace") or "{}")
    check(
        "http.auth-backups",
        code == 200 and isinstance(ab_body.get("items"), list),
        body[:140].decode("utf-8", "replace"),
    )

    code, body = call("GET", "/api/access?tail=10")
    acc_body = json.loads(body.decode("utf-8", "replace") or "{}")
    check(
        "http.access",
        code == 200 and isinstance(acc_body.get("items"), list),
        body[:140].decode("utf-8", "replace"),
    )

    code, body = call("GET", "/api/rooms")
    rooms_body = json.loads(body.decode("utf-8", "replace") or "{}")
    check(
        "http.rooms-ghost",
        code == 502 or (code == 200 and "ghost" in rooms_body),
        (str(code) + " " + body[:140].decode("utf-8", "replace")),
    )

    code, body = call("GET", "/api/bots")
    bots_body = json.loads(body.decode("utf-8", "replace") or "{}")
    check(
        "http.bots",
        code == 200
        and isinstance(bots_body.get("running"), list)
        and isinstance(bots_body.get("decks"), list)
        and "default" in bots_body
        and isinstance(bots_body.get("catalog"), list),
        body[:200].decode("utf-8", "replace"),
    )

    # `b:Rank V` 처럼 공백이 있는 덱 이름도 봇 호출로 인식해야 한다(프론트).
    from .MercuryFront import MercuryFront

    class _StubSettings(object):
        bot_enabled = True
        bot_deck = "raisemoon"
        bot_url = "http://127.0.0.1:1"

    mf = MercuryFront(_StubSettings(), lambda m: None)
    mf._known_decks = lambda: {"Rank V", "ABC", "Tearlaments"}
    check(
        "front.bot-trigger",
        mf._bot_trigger("b:Rank V") == "Rank V"
        and mf._bot_trigger("b:ABC") == "ABC"
        and mf._bot_trigger("b:abc") == "ABC"  # 대소문자 정규화
        and mf._bot_trigger("bot") == "raisemoon"
        and mf._bot_trigger("b:nope")
        == "nope"  # 없는 덱은 그대로 넘겨 botd 가 오류를 남긴다
        and mf._bot_trigger("일반방") is None,
    )

    httpd.shutdown()
    app.sup.shutdown()

    # -- 소켓 위생 (유령 방) ---------------------------------------------- #
    # 사고(2026-11-07): 클라이언트가 FIN 만 보내고 사라졌는데 프론트가 7911 업스트림을
    # 붙잡고 있어 방이 로비에 남았다 → keepalive + 예외에도 close + CLOSE_WAIT 감시.
    import inspect
    from . import MercuryFront as _mf
    from . import DuelProxy as _dp

    src_front = inspect.getsource(_mf)
    src_proxy = inspect.getsource(_dp)
    check(
        "front.keepalive",
        "_keepalive(client)" in src_front and "_keepalive(upstream)" in src_front,
    )
    check(
        "front.close-always",
        "except Exception as exc:" in src_front and "finally:" in src_front,
    )
    check(
        "front.watchdog",
        hasattr(_mf.MercuryFront, "_watch_session") and '"08", "07", "09"' in src_front,
    )
    check(
        "proxy.keepalive",
        "_keepalive(client)" in src_proxy and "_keepalive(upstream)" in src_proxy,
    )

    # _conn_state 는 /proc/net/tcp 를 읽는다 → 실제 소켓으로 상태를 찾아야 한다.
    # (Windows 개발 PC 에는 /proc 이 없으므로 컨테이너에서만 실제 검사)
    try:
        if not os.path.isdir("/proc/net"):
            raise OSError("skip: /proc 없음(컨테이너에서 검사)")
        srv_sock = pysocket.socket(pysocket.AF_INET, pysocket.SOCK_STREAM)
        srv_sock.setsockopt(pysocket.SOL_SOCKET, pysocket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        cli = pysocket.create_connection(srv_sock.getsockname(), timeout=3)
        acc, _ = srv_sock.accept()
        got = _mf._conn_state(cli.getpeername())
        cli.close()
        acc.close()
        srv_sock.close()
        check("front.conn-state", got == "01", "state=%s" % got)
    except OSError as exc:
        check("front.conn-state", str(exc).startswith("skip:"), str(exc))

    # -- 라이브 설정 불변 확인 -------------------------------------------- #
    if _live_hash:
        check(
            "selftest.live-config-untouched",
            _file_hash(_live) == _live_hash,
            "라이브 config 가 변경되었습니다: %s" % _live,
        )

    # -- report ---------------------------------------------------------- #
    from . import VERSION

    print("Multirole Web UI selftest (v%s) — modular build" % VERSION)
    print("-" * 62)
    failed = 0
    for name, passed, detail in checks:
        if not passed:
            failed += 1
        print(
            "  %-32s %s%s"
            % (
                name,
                "PASS" if passed else "FAIL",
                ("  " + detail) if (detail and not passed) else "",
            )
        )
    print("-" * 62)
    total = len(checks)
    print(
        "  %d/%d PASS%s"
        % (total - failed, total, "" if failed == 0 else "  <-- FAILURES")
    )
    print("  temp: %s" % tmp)
    return 0 if failed == 0 else 1
