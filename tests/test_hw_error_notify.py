#!/usr/bin/env python3
# EN: Tests of hw-error-notify: parsing kernel lines, grouping events, messages, the limit, the bot file, sending to
#   a Telegram stub (local HTTP server) and a full "watch" run with a fake journalctl. The real journal, /dev/kmsg
#   and Telegram are not touched. Run: python3 -m unittest discover -s tests -v (from the repo root).
# RU: Тесты hw-error-notify: разбор строк ядра, сборка событий, сообщения, лимит, файл бота, отправка в заглушку
#   Telegram (локальный HTTP-сервер) и полный прогон «watch» с поддельным journalctl. Настоящие журнал, /dev/kmsg
#   и Telegram не трогаются. Запуск: python3 -m unittest discover -s tests -v (из корня репо).
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "hw-error-notify")


def load():
    loader = importlib.machinery.SourceFileLoader("hwerr", SCRIPT)
    spec = importlib.util.spec_from_loader("hwerr", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# EN: 1.1.0: do not read the real visor client file on the test machine (or a test could send to a live visor)
# RU: 1.1.0: настоящий файл клиента визора на машине с тестами не читаем (иначе тест мог бы слать в живой визор)
os.environ["HWERR_VISOR_ENV"] = "/nonexistent/telegram-visord.env"
H = load()

# EN: A record from AMD Zen 3, kernel 7.0: a false MCE from an empty bank on CPU1 (the STATUS value is made up,
#   the real record had a kernel memory address there).
# RU: Запись с AMD Zen 3, ядро 7.0: ложный MCE из пустого банка на CPU1 (значение STATUS выдуманное,
#   в настоящей записи там был адрес из памяти ядра).
AMD_BOGUS = [
    "mce: [Hardware Error]: Machine check events logged",
    "[Hardware Error]: System Fatal error.",
    "[Hardware Error]: CPU:1 (19:21:2) MC25_STATUS[Over|UE|MiscV|AddrV|PCC|SyndV|-|Poison|Scrub]: 0xffff888812345600",
    "[Hardware Error]: Error Addr: 0x0000000000000000",
    "[Hardware Error]: IPID: 0x0000000000000000, Syndrome: 0x0000000000000000",
    "",
    "[Hardware Error]: Bank 25 is reserved.",
    "[Hardware Error]: cache level: RESV, tx: INSN",
]
AMD_CORRECTED = [
    "mce: [Hardware Error]: Machine check events logged",
    "[Hardware Error]: Corrected error, no action required.",
    "[Hardware Error]: CPU:0 (19:21:2) MC17_STATUS[-|CE|MiscV|AddrV|-|-|SyndV|CECC|-|-|-]: 0x9c2040000000011b",
    "[Hardware Error]: IPID: 0x0000009600050f00, Syndrome: 0x000000001b0a0a00",
    "[Hardware Error]: Unified Memory Controller Ext. Error Code: 0",
]
INTEL = [
    "mce: [Hardware Error]: CPU 0: Machine Check: 0 Bank 5: be00000000800400",
    "mce: [Hardware Error]: TSC 0 ADDR fef1a140 MISC 38a0000086",
    "mce: [Hardware Error]: PROCESSOR 0:906ea TIME 1700000000 SOCKET 0 APIC 0 microcode ea",
]
AER = [
    "pcieport 0000:00:01.2: AER: Corrected error message received from 0000:01:00.0",
    "nvme 0000:01:00.0: PCIe Bus Error: severity=Corrected, type=Physical Layer, (Receiver ID)",
    "nvme 0000:01:00.0:   device [1c5c:174a] error status/mask=00000001/0000e000",
    "nvme 0000:01:00.0:    [ 0] RxErr                  (First)",
]
GHES = [
    "{1}[Hardware Error]: Hardware error from APEI Generic Hardware Error Source: 0",
    "{1}[Hardware Error]: event severity: fatal",
]
BOOT_NOISE = [
    "MCE: In-kernel MCE decoding enabled.",
    "EDAC MC: Ver: 3.0.0",
    "pcieport 0000:00:07.1: AER: enabled with IRQ 29",
    "mce: CPU0: Thermal monitoring enabled (TM1)",
    "HEST: Table parsing has been initialized.",
    "usb usb3-port3: disabled by hub (EMI?), re-enabling...",
]


class Base(unittest.TestCase):
    """EN: Temporary folders are removed after the test; TG_API, TG_RETRY_S, STATE_DIR of the module are restored.
    RU: Временные папки удаляются после теста; TG_API, TG_RETRY_S, STATE_DIR модуля восстанавливаются.
    """

    def setUp(self):
        saved = (H.TG_API, H.TG_RETRY_S, H.STATE_DIR)
        self.addCleanup(lambda: setattr(H, "TG_API", saved[0]) or setattr(H, "TG_RETRY_S", saved[1])
                        or setattr(H, "STATE_DIR", saved[2]))

    def tmpdir(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        return d


def entries(lines, t0=1000.0, step=0.01, cur0=0):
    return [(f"c{cur0 + i}", t0 + i * step, ln) for i, ln in enumerate(lines)]


class TestParse(Base):
    def test_noise_ignored(self):
        for ln in BOOT_NOISE:
            self.assertFalse(H.is_match(ln), ln)

    def test_errors_matched(self):
        for ln in [AMD_BOGUS[0], AMD_BOGUS[1], INTEL[0], AER[0], GHES[0],
                   "EDAC MC0: 1 CE Single-bit ECC on mc#0csrow#1",
                   "Memory failure: 0x12345: recovery action for dirty LRU page: Recovered",
                   "Uhhuh. NMI received for unknown reason 2d on CPU 0.", H.SELFTEST_TEXT]:
            self.assertTrue(H.is_match(ln), ln)

    def test_categories(self):
        self.assertEqual(H.category(AMD_BOGUS[0]), "mce")
        self.assertEqual(H.category(GHES[0]), "apei")
        self.assertEqual(H.category(AER[0]), "aer")
        self.assertEqual(H.category("EDAC MC0: 1 UE on mc#0"), "edac")
        self.assertEqual(H.category("Memory failure: 0x1: x"), "memory")
        self.assertEqual(H.category(H.SELFTEST_TEXT), "selftest")

    def test_bogus_and_severity(self):
        self.assertTrue(H.is_bogus(AMD_BOGUS))
        self.assertFalse(H.is_bogus(AMD_CORRECTED))
        self.assertEqual(H.severity(AMD_BOGUS), "fatal")
        self.assertEqual(H.severity(AMD_CORRECTED), "corrected")
        self.assertEqual(H.severity(GHES), "fatal")
        self.assertEqual(H.severity(AER), "corrected")

    def test_entry_fields(self):
        cur, ts, msg = H.entry_fields(json.dumps({"__CURSOR": "s=1", "__REALTIME_TIMESTAMP": "1798322244666277",
                                                  "MESSAGE": "x  "}))
        self.assertEqual((cur, msg), ("s=1", "x"))
        self.assertAlmostEqual(ts, 1798322244.666277, places=3)
        _, _, msg = H.entry_fields(json.dumps({"__CURSOR": "s=2", "MESSAGE": [104, 105, 255]}))
        self.assertEqual(msg, "hi\ufffd")
        self.assertIsNone(H.entry_fields("не json"))


class TestGroups(Base):
    def test_bursts_split_by_gap(self):
        e = entries(BOOT_NOISE[:2]) + entries(AMD_BOGUS, t0=2000) + entries(["шум"], t0=2001) + \
            entries(AER, t0=2010) + entries(GHES, t0=2100)
        gs = list(H.iter_groups(e))
        self.assertEqual([g.cat for g in gs], ["mce", "aer", "apei"])
        # EN: an empty line is not a part of the event
        # RU: пустая строка не часть события
        self.assertEqual(len(gs[0].lines), len(AMD_BOGUS) - 1)
        # EN: AER detail lines are included (CONT)
        # RU: строки AER-подробностей вошли (CONT)
        self.assertEqual(len(gs[1].lines), 4)

    def test_cont_lines_alone_ignored(self):
        self.assertEqual(list(H.iter_groups(entries(AER[1:]))), [])


class TestMessage(Base):
    def test_bogus_quiet_with_note(self):
        g = next(H.iter_groups(entries(AMD_BOGUS)))
        text, loud = H.build_message(g, "pc1")
        self.assertFalse(loud)
        self.assertIn("🟡", text)
        self.assertIn("ложную запись ядра", text)
        self.assertIn("pc1", text)

    def test_fatal_loud(self):
        g = next(H.iter_groups(entries(GHES)))
        text, loud = H.build_message(g, "pc1")
        self.assertTrue(loud)
        self.assertTrue(text.startswith("🔴"))

    def test_html_escaped_and_truncated(self):
        lines = ["[Hardware Error]: <b>&x</b> " + "z" * 500] + [f"[Hardware Error]: line {i}" for i in range(40)]
        g = next(H.iter_groups(entries(lines)))
        text, _ = H.build_message(g, "<host>")
        self.assertIn("&lt;b&gt;&amp;x", text)
        self.assertIn("&lt;host&gt;", text)
        self.assertNotIn("<b>&x", text)
        self.assertIn("… и ещё 16 строк", text)
        self.assertLess(len(text), 4096)


class TestEnv(Base):
    def setUp(self):
        super().setUp()
        self.d = self.tmpdir()
        self.p = os.path.join(self.d, "bot.env")

    def write(self, text, mode=0o600):
        with open(self.p, "w") as f:
            f.write(text)
        os.chmod(self.p, mode)

    def test_parse_no_exec(self):
        env = H.parse_env('# c\nTG_BOT_TOKEN="1:a"\nexport TG_CHAT_ID=-5\nX=$(touch /tmp/pwn)\nTG_CHAT_ID=\'-7\'\n')
        self.assertEqual(env["TG_BOT_TOKEN"], "1:a")
        self.assertEqual(env["TG_CHAT_ID"], "-7")
        self.assertEqual(env["X"], "$(touch /tmp/pwn)")

    def test_owner_check(self):
        self.write("TG_BOT_TOKEN=123:abc\nTG_CHAT_ID=-1\n")
        if os.getuid() != 0:   # the file is not root's: refuse · файл не root: отказ
            self.assertIsNone(H.load_notify_env(self.p))
        self.write("TG_BOT_TOKEN=123:abc\nTG_CHAT_ID=-1\n", 0o622)
        # EN: others can write: refuse even for root
        # RU: пишут другие: отказ даже у root
        self.assertIsNone(H.load_notify_env(self.p))

    def test_validation(self):
        self.write("TG_BOT_TOKEN=bad token\nTG_CHAT_ID=-1\n")
        self.assertIsNone(H.load_notify_env(self.p, check_owner=False))
        self.write("TG_BOT_TOKEN=123:abc\nTG_CHAT_ID=-1;rm\n")
        self.assertIsNone(H.load_notify_env(self.p, check_owner=False))
        self.write("TG_BOT_TOKEN=123:abc\nTG_CHAT_ID=-100\nHOST_LABEL=pc1\nTG_THREAD_ID=x\n")
        cfg = H.load_notify_env(self.p, check_owner=False)
        self.assertEqual((cfg["chat"], cfg["host"], cfg["thread"]), ("-100", "pc1", ""))

    def test_credentials_dir(self):
        os.environ["CREDENTIALS_DIRECTORY"] = self.d
        try:
            with open(os.path.join(self.d, "notify.env"), "w") as f:
                f.write("TG_BOT_TOKEN=9:x\nTG_CHAT_ID=-2\n")
            cfg = H.load_notify_env()
            self.assertEqual(cfg["token"], "9:x")
        finally:
            del os.environ["CREDENTIALS_DIRECTORY"]


class Stub:
    """EN: Telegram stub: accepts POST /bot<token>/sendMessage, remembers (path, fields).
    RU: Заглушка Telegram: принимает POST /bot<токен>/sendMessage, запоминает (путь, поля).
    """

    def __init__(self, fail_first=0, replies=None):
        # EN: replies: [(code, body)] for the first requests (code None: not HTTP at all); then 200
        # RU: replies: [(код, тело)] на первые запросы (код None: не HTTP вообще); дальше 200
        self.got, self.tried = [], []
        self.replies = list(replies or []) or [(502, b"<html>bad gateway</html>")] * fail_first
        stub = self

        class Hd(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                fields = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                stub.tried.append(fields)
                code, body = stub.replies.pop(0) if stub.replies else (200, b'{"ok":true}')
                if code is None:
                    self.wfile.write(b"NOT HTTP AT ALL\r\n\r\n")
                    return
                if code == 200:
                    stub.got.append((self.path, fields))
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hd)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class TestTelegram(Base):
    def test_send_and_retry(self):
        stub = Stub(fail_first=1)
        try:
            H.TG_API, H.TG_RETRY_S = stub.url, 0
            res = H.tg_send({"token": "1:abc", "chat": "-5", "thread": "7", "host": "pc"}, "<b>t</b>", True)
            self.assertEqual(res, H.SENT)
            path, f = stub.got[0]
            self.assertEqual(path, "/bot1:abc/sendMessage")
            self.assertEqual((f["chat_id"], f["message_thread_id"], f["disable_notification"], f["parse_mode"]),
                             ("-5", "7", "false", "HTML"))
        finally:
            stub.close()

    def test_rate_limit_and_summary(self):
        stub = Stub()
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, self.tmpdir()
            w = H.Watcher({"token": "1:a", "chat": "-1", "thread": "", "host": "pc"})
            t = time.time()
            for k in range(3):                       # three AER events in a row · три события AER подряд
                for cur, ts, msg in entries(AER, t0=t + k * 10, cur0=k * 10):
                    w.feed(cur, ts, msg)
                w.flush()
            self.assertEqual(len(stub.got), 1)       # the first is sent, two are held · первое ушло, два отложены
            self.assertEqual(w.suppressed["aer:corrected"][0], 2)
            w.last_sent["aer:corrected"] -= H.RATE_S + 1      # 10 minutes have passed · прошло 10 минут
            w.tick()
            self.assertEqual(len(stub.got), 2)
            self.assertIn("+ ещё 1 таких же", stub.got[1][1]["text"])
            # EN: corrected: silent
            # RU: исправленные: без звука
            self.assertEqual(stub.got[1][1]["disable_notification"], "true")
        finally:
            stub.close()


class TestQueue(Base):
    def test_queue_when_offline_then_delivered(self):
        # EN: 3 failures = one failed send (3 attempts)
        # RU: 3 отказа = одна неудачная отправка (3 попытки)
        stub = Stub(fail_first=3)
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, self.tmpdir()
            cfg = {"token": "1:a", "chat": "-1", "thread": "", "host": "pc"}
            w = H.Watcher(cfg)
            for cur, ts, msg in entries(GHES, t0=time.time()):
                w.feed(cur, ts, msg)
            w.flush()
            self.assertEqual(len(w.queue), 1)
            self.assertEqual(stub.got, [])
            w2 = H.Watcher(cfg)                         # the queue survived a restart · очередь пережила перезапуск
            self.assertEqual(len(w2.queue), 1)
            w2.retry_queue(force=True)
            self.assertEqual(w2.queue, [])
            f = stub.got[0][1]
            self.assertIn("задержано", f["text"])
            self.assertEqual(f["disable_notification"], "false")   # fatal is still loud · fatal по-прежнему громко
            self.assertEqual(H.Watcher(cfg).queue, [])
        finally:
            stub.close()

    def test_api_url_from_env(self):
        d = self.tmpdir()
        p = os.path.join(d, "e")
        with open(p, "w") as f:
            f.write("TG_BOT_TOKEN=1:a\nTG_CHAT_ID=-1\nTG_API_URL=https://relay.example.org/tg/\n")
        self.assertEqual(H.load_notify_env(p, check_owner=False)["api"], "https://relay.example.org/tg")
        with open(p, "w") as f:
            f.write("TG_BOT_TOKEN=1:a\nTG_CHAT_ID=-1\nTG_API_URL=http://evil/?x\n")
        self.assertEqual(H.load_notify_env(p, check_owner=False)["api"], H.TG_API)


# --- 1.0.1: fixes after the pre-release check · исправления после проверки перед публикацией ---
AER_NEW = [  # current kernels: "Correctable", not "Corrected" · формат нынешних ядер: «Correctable», а не «Corrected»
    "pcieport 0000:00:01.2: AER: Correctable error message received from 0000:01:00.0",
    "nvme 0000:01:00.0: PCIe Bus Error: severity=Correctable, type=Physical Layer, (Receiver ID)",
    "nvme 0000:01:00.0:   device [1c5c:174a] error status/mask=00000001/0000e000",
    "nvme 0000:01:00.0:    [ 0] RxErr                  (First)",
]
# EN: kernel lines with a process or file name: any user can fake them
# RU: строки ядра с именем процесса или файла: их может подделать любой пользователь
FORGED = [
    "Memory failure:[4242]: segfault at 0 ip 0000000000401000 sp 00007ffc00000000 error 4 in a.out[401000+1000]",
    "EDAC MC0: 1 CE[4242]: segfault at 0 ip 0000000000401000 sp 00007ffc00000000 error 4 in x[401000+1000]",
    "EDAC MC0: 1 CE  (4242) used greatest stack depth: 10000 bytes left",
    "x[4242]: segfault at 0 ip 0000000000401000 sp 00007ffc00000000 error 4 in [Hardware Error].so[401000+1000]",
    "mce: x[4242]: segfault at 0 ip 0 sp 0 error 4 in Machine Check.so[401000+1000]",
    "traps: NMI SERR[4242] general protection fault ip:401000 sp:7ffc00000000 error:0 in x[401000+1000]",
    "Out of memory: Killed process 4242 (Memory failure:) total-vm:1000kB",
]
EDAC_LONG = "EDAC MC0: 1 CE memory read error on CPU_SrcID#0_MC#0_Chan#0_DIMM#0 (" + "x" * 380 + ")"
CFG = {"token": "1:a", "chat": "-1", "thread": "", "host": "pc"}


def tg_reply(code, desc="", **params):
    return code, json.dumps({"ok": False, "error_code": code, "description": desc, "parameters": params}).encode()


class VisorStub:
    """EN: Visor stub: POST /v1/send (JSON, Bearer), replies with the given code; remembers (header, body).
    RU: Заглушка визора: POST /v1/send (JSON, Bearer), отвечает кодом code; запоминает (заголовок, тело).
    """

    def __init__(self, code=202):
        self.code, self.got = code, []
        stub = self

        class Hd(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                stub.got.append((self.headers.get("Authorization"), json.loads(self.rfile.read(n))))
                self.send_response(stub.code)
                self.end_headers()
                self.wfile.write(b'{"id":"x"}')

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hd)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class TestVisor(Base):
    """EN: 1.1.0: sending through the telegram-visord-notify visor and the direct fallback path.
    RU: 1.1.0: отправка через визор telegram-visord-notify и запасной путь напрямую.
    """

    def cfg(self, url, fallback=600):
        return {"token": "1:a", "chat": "-1", "thread": "", "host": "pc",
                "visor": {"url": url, "token": "k" * 20, "fallback": fallback}}

    def test_sent_via_visor_without_own_footer(self):
        tg, vs = Stub(), VisorStub(202)
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = tg.url, 0, self.tmpdir()
            w = H.Watcher(self.cfg(vs.url))
            for cur, ts, msg in entries(GHES, t0=time.time()):
                w.feed(cur, ts, msg)
            w.flush()
            self.assertEqual(tg.tried, [])                    # nothing was sent directly · напрямую не слали
            auth, body = vs.got[0]
            self.assertEqual(auth, "Bearer " + "k" * 20)
            self.assertEqual((body["service"], body["level"], body["silent"]), ("hw-error-notify", "crit", False))
            self.assertNotIn("🖥", body["text"])               # the visor adds the footer · подпись ставит визор
            self.assertEqual(w.queue, [])
        finally:
            tg.close()
            vs.close()

    def test_rejected_key_goes_direct(self):
        tg, vs = Stub(), VisorStub(401)
        try:
            H.TG_API, H.TG_RETRY_S = tg.url, 0
            self.assertEqual(H.deliver(self.cfg(vs.url), "x\n<i>🖥 pc · hw-error-notify</i>", False), H.SENT)
            self.assertEqual(len(vs.got), 1)
            self.assertIn("🖥 pc", tg.got[0][1]["text"])  # directly: with its own footer · напрямую: со своей подписью
        finally:
            tg.close()
            vs.close()

    def test_visor_down_waits_then_direct(self):
        tg = Stub()
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = tg.url, 0, self.tmpdir()
            dead = "http://127.0.0.1:9"  # discard port: connection refused · порт discard: соединение отвергнуто
            w = H.Watcher(self.cfg(dead))
            for cur, ts, msg in entries(GHES, t0=time.time()):
                w.feed(cur, ts, msg)
            w.flush()
            # EN: visor unavailable: waits in own queue
            # RU: визор недоступен: ждёт в своей очереди
            self.assertEqual(len(w.queue), 1)
            w.retry_queue(force=True)
            # EN: 10 minutes have not passed yet
            # RU: 10 минут ещё не прошло
            self.assertEqual((len(w.queue), tg.tried), (1, []))
            w.queue[0]["ts"] -= 601
            w.retry_queue(force=True)
            self.assertEqual(w.queue, [])
            text = tg.got[0][1]["text"]
            self.assertIn("мимо визора", text)
            self.assertIn("задержано", text)
        finally:
            tg.close()

    def test_pc_only_waits(self):
        tg = Stub()
        try:
            H.TG_API, H.TG_RETRY_S = tg.url, 0
            res = H.deliver(self.cfg("http://127.0.0.1:9", fallback=0), "x", True, ts=time.time() - 86000)
            self.assertEqual((res, tg.tried), (H.RETRY, []))
        finally:
            tg.close()

    def test_queue_via_visor_passes_ts(self):
        vs = VisorStub(202)
        try:
            H.STATE_DIR = self.tmpdir()
            w = H.Watcher(self.cfg(vs.url))
            w.queue = [{"text": "old\n<i>🖥 pc · hw-error-notify</i>", "loud": False, "ts": 1000.0}]
            w.retry_queue(force=True)
            body = vs.got[0][1]
            # EN: the visor will add "delayed"
            # RU: «задержано» допишет визор
            self.assertEqual((body["ts"], body["text"]), (1000.0, "old"))
            self.assertEqual(w.queue, [])
        finally:
            vs.close()

    def test_load_visor_env(self):
        d = self.tmpdir()
        p = os.path.join(d, "v.env")
        open(p, "w").close()
        # EN: empty (SetCredential): no visor
        # RU: пустой (SetCredential): нет визора
        self.assertIsNone(H.load_visor_env(p, check_owner=False))
        with open(p, "w") as f:
            # EN: 1.1.1: fallback SetCredential=visord.env:#
            # RU: 1.1.1: запасное SetCredential=visord.env:#
            f.write("#")
        self.assertIsNone(H.load_visor_env(p, check_owner=False))
        with open(p, "w") as f:
            f.write("TV_URL=https://alerts.example.org\nTV_TOKEN=" + "a" * 43 + "\nTV_FALLBACK_AFTER=0\n")
        self.assertEqual(H.load_visor_env(p, check_owner=False)["fallback"], 0)
        with open(p, "w") as f:
            f.write("TV_URL=ftp://x\nTV_TOKEN=" + "a" * 43 + "\n")
        self.assertIsNone(H.load_visor_env(p, check_owner=False))
        self.assertIsNone(H.load_visor_env(os.path.join(d, "нет")))
        os.environ["CREDENTIALS_DIRECTORY"] = d
        try:
            with open(os.path.join(d, "visord.env"), "w") as f:
                f.write("TV_URL=http://gateway.example:9890\nTV_TOKEN=" + "b" * 43 + "\nTV_FALLBACK_AFTER=600\n")
            self.assertEqual(H.load_visor_env()["fallback"], 600)
        finally:
            del os.environ["CREDENTIALS_DIRECTORY"]


class TestHardening(Base):
    def test_new_aer_format(self):
        self.assertTrue(H.is_match(AER_NEW[0]))
        gs = list(H.iter_groups(entries(AER_NEW)))
        self.assertEqual(len(gs), 1)
        self.assertEqual(len(gs[0].lines), 4)
        self.assertEqual(H.severity(gs[0].lines), "corrected")
        self.assertFalse(H.build_message(gs[0], "pc")[1])   # corrected: silent · исправленная: без звука
        self.assertEqual(H.severity(["pcieport 0000:00:01.2: AER: Multiple Correctable error message received"]),
                         "corrected")

    def test_forged_lines_ignored(self):
        for ln in FORGED:
            self.assertFalse(H.is_match(ln), ln)

    def test_storm_split(self):
        gs = list(H.iter_groups(entries([EDAC_LONG] * 500, step=0.1)))
        self.assertGreaterEqual(len(gs), 3)
        self.assertTrue(all(len(g.lines) <= H.GROUP_MAX_LINES for g in gs))
        self.assertTrue(all(g.last_ts - g.first_ts <= H.GROUP_MAX_S for g in gs))
        self.assertEqual(sum(len(g.lines) for g in gs), 500)

    def test_long_lines_fit_telegram(self):
        g = next(H.iter_groups(entries([EDAC_LONG] * 25)))
        text, _ = H.build_message(g, "pc", suppressed=3, since_ts=1000)
        self.assertLess(len(text) + 100, 4096)  # + the "delayed" mark from the queue · + пометка «задержано» из очереди
        self.assertIn("… и ещё", text)

    def test_selftest_not_merged(self):
        gs = list(H.iter_groups(entries(AMD_BOGUS) + entries([H.SELFTEST_TEXT], t0=1000.5)))
        self.assertEqual([g.cat for g in gs], ["mce", "selftest"])

    def test_fatal_not_hidden_by_corrected(self):
        stub = Stub()
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, self.tmpdir()
            w = H.Watcher(CFG)
            t = time.time()
            for k, ln in enumerate(["EDAC MC0: 1 CE on mc#0csrow#1", "EDAC MC0: 1 UE on mc#0csrow#1"]):
                w.feed(f"c{k}", t + k * 60, ln)
                w.flush()
            self.assertEqual(len(stub.got), 2)
            self.assertEqual([f["disable_notification"] for _, f in stub.got], ["true", "false"])
        finally:
            stub.close()

    def test_suppressed_survive_restart(self):
        stub = Stub()
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, self.tmpdir()
            w = H.Watcher(CFG)
            t = time.time()
            for k in range(2):
                for cur, ts, msg in entries(AER, t0=t + k * 10, cur0=k * 10):
                    w.feed(cur, ts, msg)
                w.flush()
            self.assertEqual(len(stub.got), 1)
            w2 = H.Watcher(CFG)  # the service crashed and restarted · служба упала и перезапустилась
            self.assertEqual(w2.suppressed["aer:corrected"][0], 1)
            w2.tick()
            self.assertEqual(len(stub.got), 2)
            self.assertEqual(H.Watcher(CFG).suppressed, {})
        finally:
            stub.close()

    def test_rejected_message_does_not_block(self):
        stub = Stub(replies=[tg_reply(400, "Bad Request: message is too long"),
                             tg_reply(413, "Request Entity Too Large")])
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, self.tmpdir()
            w = H.Watcher(CFG)
            w.send(next(H.iter_groups(entries(GHES))))
            self.assertEqual((w.queue, stub.got), ([], []))     # 400: not queued · 400: не в очередь
            w.queue = [{"text": "старое", "loud": True, "ts": time.time()},
                       {"text": "новое", "loud": True, "ts": time.time()}]
            w.retry_queue(force=True)  # 413 on the first: removed, second sent · 413 на первое: убрано, второе ушло
            self.assertEqual(w.queue, [])
            self.assertEqual(len(stub.got), 1)
            self.assertTrue(stub.got[0][1]["text"].startswith("новое"))
        finally:
            stub.close()

    def test_broken_bot_keeps_queue(self):
        # EN: the bot is broken (401/403/404, 400 "chat not found"): the message waits, the queue stays; one attempt
        # RU: бот сломан (401/403/404, 400 «chat not found»): сообщение ждёт, очередь не стирается; одна попытка
        stub = Stub(replies=[tg_reply(401, "Unauthorized"), tg_reply(404, "Not Found"),
                             tg_reply(400, "Bad Request: chat not found"),
                             tg_reply(400, "Bad Request: message thread not found")])
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, self.tmpdir()
            w = H.Watcher(CFG)
            w.queue = [{"text": f"старое {i}", "loud": False, "ts": time.time()} for i in range(2)]
            # EN: queue not empty: third, no attempt
            # RU: очередь не пуста: встаёт третьим без попытки
            w.send(next(H.iter_groups(entries(GHES))))
            self.assertEqual((len(w.queue), len(stub.tried)), (3, 0))
            # EN: replies in turn: 401, 404, chat not found, thread not found
            # RU: ответы по очереди: 401, 404, chat not found, thread not found
            for k in range(1, 5):
                w.retry_queue(force=True)
                self.assertEqual((len(w.queue), len(stub.tried)), (3, k))
            self.assertEqual(len(H.Watcher(CFG).queue), 3)     # and on disk too · и на диске тоже
            w.retry_queue(force=True)                            # fixed · починили
            self.assertEqual(w.queue, [])
            self.assertEqual([f["disable_notification"] for _, f in stub.got], ["true", "true", "false"])
            self.assertEqual(H.tg_send(CFG, "x", False, attempts=1), H.SENT)
        finally:
            stub.close()

    def test_token_masked_in_log_description(self):
        self.assertEqual(H._desc({"description": "Not Found: /bot123456:AAEabcdefghijklmnopqrstuvwxyz/x"}),
                         "Not Found: bot<токен>")

    def test_retry_after_and_bad_replies(self):
        stub = Stub(replies=[tg_reply(429, "Too Many Requests", retry_after=1)])
        bad = Stub(replies=[(403, b"<html>proxy says no</html>"), (None, b"")])
        try:
            H.TG_API, H.TG_RETRY_S = stub.url, 0
            t = time.monotonic()
            self.assertEqual(H.tg_send(CFG, "x", False, attempts=2), H.SENT)
            self.assertGreaterEqual(time.monotonic() - t, 0.9)   # waited for retry_after · ждал retry_after
            H.TG_API = bad.url
            # EN: not Bot API: retry
            # RU: не Bot API: повторить
            self.assertEqual(H.tg_send(CFG, "x", False, attempts=1), H.RETRY)
            # EN: not HTTP: no crash
            # RU: не HTTP: без падения
            self.assertEqual(H.tg_send(CFG, "x", False, attempts=1), H.RETRY)
        finally:
            stub.close()
            bad.close()

    def test_env_inline_comments(self):
        env = H.parse_env("TG_API_URL=https://relay.example.org/x   # свой Bot API\n"
                          "TG_THREAD_ID=42   # тема\nHOST_LABEL=\"my pc\"  # имя\nA='q # w'\nX=a#b\n")
        self.assertEqual((env["TG_API_URL"], env["TG_THREAD_ID"], env["HOST_LABEL"], env["A"], env["X"]),
                         ("https://relay.example.org/x", "42", "my pc", "q # w", "a#b"))

    def test_queue_file_garbage(self):
        H.STATE_DIR = self.tmpdir()
        with open(os.path.join(H.STATE_DIR, "queue.json"), "w") as f:
            json.dump([{"text": "ok", "ts": 1}, {"text": "bad", "ts": "x"}, "мусор"], f)
        with open(os.path.join(H.STATE_DIR, "suppressed.json"), "w") as f:
            json.dump({"a": {"n": "x"}, "b": {"n": 1, "since": 1, "cat": "nope", "lines": ["l"]}}, f)
        w = H.Watcher(None)
        self.assertEqual([m["text"] for m in w.queue], ["ok"])
        self.assertEqual(w.suppressed, {})


FAKE_JOURNALCTL = r'''#!/usr/bin/env python3
import json, os, sys, time
with open(os.environ["FAKE_ARGS"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
for ln in open(os.environ["FAKE_LINES"]):
    sys.stdout.write(ln); sys.stdout.flush()
time.sleep(float(os.environ.get("FAKE_HOLD", "0")))
if os.environ.get("FAKE_RC") == "TERM":   # как при остановке службы: systemd убил и journalctl
    os.kill(os.getpid(), 15)
sys.exit(int(os.environ.get("FAKE_RC", "0")))
'''


class TestWatchEndToEnd(Base):
    def test_watch_sends_and_resumes(self):
        d = self.tmpdir()
        fake = os.path.join(d, "journalctl")
        with open(fake, "w") as f:
            f.write(FAKE_JOURNALCTL)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        lines = os.path.join(d, "lines.json")
        now_us = int(time.time() * 1e6)
        with open(lines, "w") as f:
            for i, ln in enumerate(BOOT_NOISE + AMD_BOGUS + [H.SELFTEST_TEXT]):
                # EN: self-test is a separate event
                # RU: самопроверка: отдельным событием
                gap = 10_000_000 if ln == H.SELFTEST_TEXT else 0
                f.write(json.dumps({"__CURSOR": f"s=x;i={i}", "__REALTIME_TIMESTAMP": str(now_us + i * 1000 + gap),
                                    "MESSAGE": ln}) + "\n")
        cred = os.path.join(d, "cred")
        os.mkdir(cred)
        with open(os.path.join(cred, "notify.env"), "w") as f:
            f.write("TG_BOT_TOKEN=1:abc\nTG_CHAT_ID=-42\nHOST_LABEL=testpc\n")
        stub = Stub()
        env = dict(os.environ, HWERR_JOURNALCTL=fake, HWERR_TG_API=stub.url, HWERR_TG_RETRY_S="0",
                   STATE_DIRECTORY=os.path.join(d, "state"), CREDENTIALS_DIRECTORY=cred,
                   FAKE_ARGS=os.path.join(d, "args"), FAKE_LINES=lines, FAKE_HOLD="1")
        try:
            p = subprocess.run([sys.executable, SCRIPT, "watch"], env=env, capture_output=True, text=True,
                               timeout=60, check=False)
            # EN: journalctl ended → code 1 (restart)
            # RU: journalctl закончился → код 1 (перезапуск)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            texts = [f["text"] for _, f in stub.got]
            self.assertEqual(len(texts), 2, p.stdout)
            self.assertIn("ложную запись ядра", texts[0])
            self.assertIn("Самопроверка", texts[1])
            self.assertTrue(all(f["chat_id"] == "-42" for _, f in stub.got))
            with open(os.path.join(d, "state", "cursor")) as f:
                self.assertEqual(f.read().strip(), f"s=x;i={len(BOOT_NOISE) + len(AMD_BOGUS)}")
            # EN: second run: continues from the cursor, journalctl is called without -k (or the last boot would be lost)
            # RU: второй запуск: продолжает с курсора, и journalctl вызывается без -k (иначе потеряли бы прошлую загрузку)
            open(lines, "w").close()
            subprocess.run([sys.executable, SCRIPT, "watch"], env=env, capture_output=True, timeout=60, check=False)
            with open(os.path.join(d, "args")) as f:
                a1, a2 = [json.loads(x) for x in f]
            self.assertIn("-n", a1)
            self.assertNotIn("-k", a1)
            self.assertIn("_TRANSPORT=kernel", a1)
            self.assertEqual(a2[a2.index("--after-cursor") + 1], f"s=x;i={len(BOOT_NOISE) + len(AMD_BOGUS)}")
            # EN: the token does not get into the log
            # RU: токен не попадает в журнал службы
            self.assertNotIn("1:abc", p.stdout + p.stderr)
        finally:
            stub.close()

    def test_bad_cursor_forgotten(self):
        d = self.tmpdir()
        fake = os.path.join(d, "journalctl")
        with open(fake, "w") as f:
            f.write(FAKE_JOURNALCTL)
        os.chmod(fake, 0o755)
        lines = os.path.join(d, "lines.json")
        open(lines, "w").close()
        state = os.path.join(d, "state")
        os.mkdir(state)
        with open(os.path.join(state, "cursor"), "w") as f:
            # EN: a cursor torn during a write: journalctl will not accept it
            # RU: оборванный при записи курсор: journalctl его не примет
            f.write("s=torn;i=")
        env = dict(os.environ, HWERR_JOURNALCTL=fake, STATE_DIRECTORY=state, HWERR_NOTIFY_ENV=os.path.join(d, "no"),
                   FAKE_ARGS=os.path.join(d, "args"), FAKE_LINES=lines, FAKE_RC="1")
        env.pop("CREDENTIALS_DIRECTORY", None)
        p = subprocess.run([sys.executable, SCRIPT, "watch"], env=env, capture_output=True, text=True,
                           timeout=60, check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("удалено", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(state, "cursor")))

    def test_stop_signal_is_not_failure(self):
        d = self.tmpdir()
        fake = os.path.join(d, "journalctl")
        with open(fake, "w") as f:
            f.write(FAKE_JOURNALCTL)
        os.chmod(fake, 0o755)
        lines = os.path.join(d, "lines.json")
        open(lines, "w").close()
        env = dict(os.environ, HWERR_JOURNALCTL=fake, STATE_DIRECTORY=os.path.join(d, "state"),
                   HWERR_NOTIFY_ENV=os.path.join(d, "no"), FAKE_ARGS=os.path.join(d, "args"), FAKE_LINES=lines,
                   FAKE_RC="TERM")
        env.pop("CREDENTIALS_DIRECTORY", None)
        p = subprocess.run([sys.executable, SCRIPT, "watch"], env=env, capture_output=True, text=True,
                           timeout=60, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_scan(self):
        d = self.tmpdir()
        fake = os.path.join(d, "journalctl")
        with open(fake, "w") as f:
            f.write(FAKE_JOURNALCTL)
        os.chmod(fake, 0o755)
        lines = os.path.join(d, "lines.json")
        with open(lines, "w") as f:
            for i, ln in enumerate(AMD_BOGUS):
                f.write(json.dumps({"__CURSOR": f"c{i}", "__REALTIME_TIMESTAMP": "1798322244666277",
                                    "MESSAGE": ln}) + "\n")
        env = dict(os.environ, HWERR_JOURNALCTL=fake, FAKE_ARGS=os.path.join(d, "args"), FAKE_LINES=lines)
        p = subprocess.run([sys.executable, SCRIPT, "scan", "--since", "-30d"], env=env, capture_output=True,
                           text=True, timeout=30, check=False)
        self.assertEqual(p.returncode, 0)
        self.assertIn("ПОХОЖЕ НА ЛОЖНУЮ ЗАПИСЬ ЯДРА", p.stdout)
        self.assertIn("событий: 1", p.stdout)

    def test_selftest_writes_kmsg(self):
        d = self.tmpdir()
        k = os.path.join(d, "kmsg")
        # EN: selftest does not create the file (O_WRONLY without O_CREAT), as with /dev/kmsg
        # RU: selftest не создаёт файл (O_WRONLY без O_CREAT), как /dev/kmsg
        open(k, "w").close()
        p = subprocess.run([sys.executable, SCRIPT, "selftest"], env=dict(os.environ, HWERR_KMSG=k),
                           capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(p.returncode, 0)
        with open(k) as f:
            line = f.read()
        self.assertTrue(line.startswith("<4>hw-error-notify self-test"))
        self.assertTrue(H.is_match(line[3:].strip()))


if __name__ == "__main__":
    unittest.main()
