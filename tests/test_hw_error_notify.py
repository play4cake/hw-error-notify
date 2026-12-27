#!/usr/bin/env python3
# Тесты hw-error-notify: разбор строк ядра, сборка событий, сообщения, лимит, файл бота, отправка в заглушку
# Telegram (локальный HTTP-сервер) и полный прогон «watch» с поддельным journalctl. Настоящие журнал, /dev/kmsg
# и Telegram не трогаются. Запуск: python3 -m unittest discover -s tests -v (из корня репо).
import http.server
import importlib.machinery
import importlib.util
import json
import os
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


H = load()

# Настоящая запись с Ryzen 7 5800X3D, ядро 7.0.0-56 (2026-12-27): ложный MCE из пустого банка на CPU1.
AMD_BOGUS = [
    "mce: [Hardware Error]: Machine check events logged",
    "[Hardware Error]: System Fatal error.",
    "[Hardware Error]: CPU:1 (19:21:2) MC25_STATUS[Over|UE|MiscV|AddrV|PCC|SyndV|-|Poison|Scrub]: 0xffff8d0cad889a00",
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


def entries(lines, t0=1000.0, step=0.01, cur0=0):
    return [(f"c{cur0 + i}", t0 + i * step, ln) for i, ln in enumerate(lines)]


class TestParse(unittest.TestCase):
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


class TestGroups(unittest.TestCase):
    def test_bursts_split_by_gap(self):
        e = entries(BOOT_NOISE[:2]) + entries(AMD_BOGUS, t0=2000) + entries(["шум"], t0=2001) + \
            entries(AER, t0=2010) + entries(GHES, t0=2100)
        gs = list(H.iter_groups(e))
        self.assertEqual([g.cat for g in gs], ["mce", "aer", "apei"])
        self.assertEqual(len(gs[0].lines), len(AMD_BOGUS) - 1)   # пустая строка — не часть события
        self.assertEqual(len(gs[1].lines), 4)                    # строки AER-подробностей вошли (CONT)

    def test_cont_lines_alone_ignored(self):
        self.assertEqual(list(H.iter_groups(entries(AER[1:]))), [])


class TestMessage(unittest.TestCase):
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


class TestEnv(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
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
        if os.getuid() != 0:   # файл не root — отказ
            self.assertIsNone(H.load_notify_env(self.p))
        self.write("TG_BOT_TOKEN=123:abc\nTG_CHAT_ID=-1\n", 0o622)
        self.assertIsNone(H.load_notify_env(self.p))   # пишут другие — отказ даже у root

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
    """Заглушка Telegram: принимает POST /bot<токен>/sendMessage, запоминает (путь, поля)."""

    def __init__(self, fail_first=0):
        self.got, self.fail = [], fail_first
        stub = self

        class Hd(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                fields = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                if stub.fail > 0:
                    stub.fail -= 1
                    self.send_response(502)
                else:
                    stub.got.append((self.path, fields))
                    self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hd)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class TestTelegram(unittest.TestCase):
    def test_send_and_retry(self):
        stub = Stub(fail_first=1)
        try:
            H.TG_API, H.TG_RETRY_S = stub.url, 0
            ok = H.tg_send({"token": "1:abc", "chat": "-5", "thread": "7", "host": "pc"}, "<b>t</b>", True)
            self.assertTrue(ok)
            path, f = stub.got[0]
            self.assertEqual(path, "/bot1:abc/sendMessage")
            self.assertEqual((f["chat_id"], f["message_thread_id"], f["disable_notification"], f["parse_mode"]),
                             ("-5", "7", "false", "HTML"))
        finally:
            stub.close()

    def test_rate_limit_and_summary(self):
        stub = Stub()
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, tempfile.mkdtemp()
            w = H.Watcher({"token": "1:a", "chat": "-1", "thread": "", "host": "pc"})
            t = time.time()
            for k in range(3):                       # три события AER подряд
                for cur, ts, msg in entries(AER, t0=t + k * 10, cur0=k * 10):
                    w.feed(cur, ts, msg)
                w.flush()
            self.assertEqual(len(stub.got), 1)       # первое ушло, два отложены
            self.assertEqual(w.suppressed["aer"][0], 2)
            w.last_sent["aer"] -= H.RATE_S + 1      # прошло 10 минут
            w.tick()
            self.assertEqual(len(stub.got), 2)
            self.assertIn("+ ещё 1 таких же", stub.got[1][1]["text"])
            self.assertEqual(stub.got[1][1]["disable_notification"], "true")   # исправленные — без звука
        finally:
            stub.close()


class TestQueue(unittest.TestCase):
    def test_queue_when_offline_then_delivered(self):
        stub = Stub(fail_first=3)                     # 3 отказа = одна неудачная отправка (3 попытки)
        try:
            H.TG_API, H.TG_RETRY_S, H.STATE_DIR = stub.url, 0, tempfile.mkdtemp()
            cfg = {"token": "1:a", "chat": "-1", "thread": "", "host": "pc"}
            w = H.Watcher(cfg)
            for cur, ts, msg in entries(GHES, t0=time.time()):
                w.feed(cur, ts, msg)
            w.flush()
            self.assertEqual(len(w.queue), 1)
            self.assertEqual(stub.got, [])
            w2 = H.Watcher(cfg)                         # очередь пережила перезапуск
            self.assertEqual(len(w2.queue), 1)
            w2.retry_queue(force=True)
            self.assertEqual(w2.queue, [])
            f = stub.got[0][1]
            self.assertIn("задержано", f["text"])
            self.assertEqual(f["disable_notification"], "false")   # fatal — по-прежнему громко
            self.assertEqual(H.Watcher(cfg).queue, [])
        finally:
            stub.close()

    def test_api_url_from_env(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "e")
        with open(p, "w") as f:
            f.write("TG_BOT_TOKEN=1:a\nTG_CHAT_ID=-1\nTG_API_URL=https://relay.example.org/tg/\n")
        self.assertEqual(H.load_notify_env(p, check_owner=False)["api"], "https://relay.example.org/tg")
        with open(p, "w") as f:
            f.write("TG_BOT_TOKEN=1:a\nTG_CHAT_ID=-1\nTG_API_URL=http://evil/?x\n")
        self.assertEqual(H.load_notify_env(p, check_owner=False)["api"], H.TG_API)


FAKE_JOURNALCTL = r'''#!/usr/bin/env python3
import json, os, sys, time
with open(os.environ["FAKE_ARGS"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
for ln in open(os.environ["FAKE_LINES"]):
    sys.stdout.write(ln); sys.stdout.flush()
time.sleep(float(os.environ.get("FAKE_HOLD", "0")))
'''


class TestWatchEndToEnd(unittest.TestCase):
    def test_watch_sends_and_resumes(self):
        d = tempfile.mkdtemp()
        fake = os.path.join(d, "journalctl")
        with open(fake, "w") as f:
            f.write(FAKE_JOURNALCTL)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        lines = os.path.join(d, "lines.json")
        now_us = int(time.time() * 1e6)
        with open(lines, "w") as f:
            for i, ln in enumerate(BOOT_NOISE + AMD_BOGUS + [H.SELFTEST_TEXT]):
                gap = 10_000_000 if ln == H.SELFTEST_TEXT else 0   # самопроверка — отдельным событием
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
            p = subprocess.run([sys.executable, SCRIPT, "watch"], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)   # journalctl закончился → код 1 (перезапуск)
            texts = [f["text"] for _, f in stub.got]
            self.assertEqual(len(texts), 2, p.stdout)
            self.assertIn("ложную запись ядра", texts[0])
            self.assertIn("Самопроверка", texts[1])
            self.assertTrue(all(f["chat_id"] == "-42" for _, f in stub.got))
            with open(os.path.join(d, "state", "cursor")) as f:
                self.assertEqual(f.read().strip(), f"s=x;i={len(BOOT_NOISE) + len(AMD_BOGUS)}")
            # второй запуск: продолжает с курсора, и journalctl вызывается без -k (иначе потеряли бы прошлую загрузку)
            open(lines, "w").close()
            subprocess.run([sys.executable, SCRIPT, "watch"], env=env, capture_output=True, timeout=60)
            with open(os.path.join(d, "args")) as f:
                a1, a2 = [json.loads(x) for x in f]
            self.assertIn("-n", a1)
            self.assertNotIn("-k", a1)
            self.assertIn("_TRANSPORT=kernel", a1)
            self.assertEqual(a2[a2.index("--after-cursor") + 1], f"s=x;i={len(BOOT_NOISE) + len(AMD_BOGUS)}")
            self.assertNotIn("1:abc", p.stdout + p.stderr)   # токен не попадает в журнал службы
        finally:
            stub.close()

    def test_scan(self):
        d = tempfile.mkdtemp()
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
                           text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertIn("ПОХОЖЕ НА ЛОЖНУЮ ЗАПИСЬ ЯДРА", p.stdout)
        self.assertIn("событий: 1", p.stdout)

    def test_selftest_writes_kmsg(self):
        d = tempfile.mkdtemp()
        k = os.path.join(d, "kmsg")
        p = subprocess.run([sys.executable, SCRIPT, "selftest"], env=dict(os.environ, HWERR_KMSG=k),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        with open(k) as f:
            line = f.read()
        self.assertTrue(line.startswith("<4>hw-error-notify self-test"))
        self.assertTrue(H.is_match(line[3:].strip()))


if __name__ == "__main__":
    unittest.main()
