# Changelog

## Unreleased

- README: a table of contents for both languages; documentation only.
- README: a banner, pictures (Telegram messages, terminals, diagram) and one row of badges; no code changes.
- README: the English and Russian parts now match, comments moved out of the code blocks. No code changes.

## 1.1.1 — 2026-12-28

- Fix: the fallback for machines without the gateway file is now `SetCredential=visord.env:#` instead of an empty
  `SetCredential=visord.env:`. systemd 255 and 257 drop the empty value in a unit file ("Invalid syntax, ignoring"),
  so without `/etc/telegram-visord.env` the 1.1.0 service would not start. The empty value only works through
  `systemd-run -p`, which is how 1.1.0 was checked.
- A gateway file with only a comment (`#`) means "no gateway": messages go straight to Telegram, no warning in the log.
- Checked with a real unit on systemd 259 (without the file the service gets `#` and starts, with the file it gets the
  file); `systemd-analyze verify` is clean on 255, 257 and 259. 42 tests.

## 1.1.0 — 2026-12-28

- Optional alert gateway. If `/etc/telegram-visord.env` exists (`TV_URL`, `TV_TOKEN`, `TV_FALLBACK_AFTER`), messages
  are POSTed as JSON to `${TV_URL}/v1/send` with `Authorization: Bearer ${TV_TOKEN}`; the gateway queues them, picks
  the bot and adds the footer. Loud messages go as `crit`, quiet ones as `info`.
- Gateway rejects the request or the key (400/401/403/413): the message goes straight to Telegram. Gateway down: the
  message waits in the local queue; after `TV_FALLBACK_AFTER` seconds it goes straight to Telegram with a note
  (`0` = only wait).
- The service gets the file from systemd (`LoadCredential=visord.env`); without the file `SetCredential=visord.env:`
  gives an empty value and nothing changes (does not work in a unit file, fixed in 1.1.1). `install.sh` adds these lines only on systemd 250 or newer.
- 42 tests.

## 1.0.2 — 2026-12-27

- Telegram answers 401, 403, 404 and a 400 about the bot setup ("chat not found", "thread not found", the group
  upgraded to a supergroup) no longer empty the queue: the message waits until the bot is fixed (one try instead of
  three, a line in the log). Only other 400s and 413, which reject the message itself, drop it.
- Anything that looks like a bot token in Telegram's error description is masked in the log; queue log lines no longer
  blame the connection when the cause is the bot.
- 36 tests.

## 1.0.1 — 2026-12-27

Fixes from an independent review before publishing:
- A message the Bot API rejects for good (4xx) is logged and dropped instead of blocking the queue forever; on 429
  the service waits `retry_after`. The event text is capped at about 3000 characters (25 long EDAC lines exceeded
  Telegram's 4096 limit).
- PCIe AER messages of current kernels ("Correctable error message received") are detected and treated as corrected.
- An error storm is cut into events of at most 200 lines or 30 seconds (before, the event never closed and memory
  grew).
- The rate limit is per category and severity, so an uncorrected error no longer waits behind corrected ones;
  held-back events are kept on disk.
- The bot file: a trailing `# comment` is no longer part of the value (`TG_API_URL`, `TG_THREAD_ID`, `HOST_LABEL`).
- Any network error or broken relay reply (`http.client.*`) no longer crashes the service.
- A broken journal cursor is forgotten instead of causing an endless restart loop; the cursor and queue are written
  with fsync.
- Stopping the service no longer marks it failed.
- Kernel lines must start with a subsystem prefix; lines with process or file names are ignored, so alerts can't be
  faked by a local user.
- `install.sh` checks systemd ≥ 247 and that the service sees the bot; `selftest` opens `/dev/kmsg` without create or
  truncate and refuses with `kernel.printk_devkmsg=off`.
- 34 tests; CI runs them on Python 3.8 and the current Python.

## 1.0.0 — 2026-12-27

- First release: a systemd service that watches the kernel log (MCE, EDAC, PCIe AER, APEI/GHES/BERT, Memory failure,
  NMI) and sends events to Telegram.
- A burst of lines (gaps ≤ 3 s) is one event and one message; one category at most once per 10 minutes, the rest as a
  summary.
- False MCE records of kernels 6.18–7.0 on AMD Zen 3 (unpopulated SMCA banks: "Bank N is reserved", IPID 0) are sent
  silently with a note.
- Journal cursor: after a restart or reboot the service reads what it missed, including lines written before a crash.
- Queue of unsent messages (no connection to Telegram → retry every 5 minutes, marked "delayed"); optional
  `TG_API_URL`.
- Commands `watch`, `scan`, `test`, `selftest`; `install.sh`, `deploy.sh`; 21 tests, ShellCheck.
