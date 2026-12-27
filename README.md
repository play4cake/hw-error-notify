<p align="center"><a href="#english">🇬🇧 English</a> · <a href="#russian">🇷🇺 Русский</a></p>

<p align="center">
  <a href="https://github.com/play4cake/hw-error-notify/actions/workflows/ci.yml"><img src="https://github.com/play4cake/hw-error-notify/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/kernel-MCE%20%C2%B7%20EDAC%20%C2%B7%20AER%20%C2%B7%20APEI-555?logo=linux&logoColor=white" alt="MCE EDAC AER APEI">
  <img src="https://img.shields.io/badge/systemd-service-30D475?logo=linux&logoColor=white" alt="systemd service">
  <img src="https://img.shields.io/badge/python-3.8+%20stdlib-3776AB?logo=python&logoColor=white" alt="Python 3.8+">
  <img src="https://img.shields.io/badge/Telegram-alerts-26A5E4?logo=telegram&logoColor=white" alt="Telegram">
  <img src="https://img.shields.io/badge/license-MIT-lightgrey" alt="MIT">
</p>

<a id="english"></a>

# 🩺 hw-error-notify

A small systemd service that watches the kernel log and sends **hardware errors** to Telegram as soon as they
appear, so you don't find them weeks later by chance:

- **MCE**: machine check errors of the CPU (`[Hardware Error]`, `mce:`): caches, memory controller, buses;
- **EDAC**: corrected and uncorrected memory errors (`EDAC MC0: 1 CE …`);
- **PCIe AER**: PCIe bus errors (GPU, NVMe, network cards);
- **APEI / GHES / BERT**: errors reported by the firmware, including ones recorded before a reboot;
- **Memory failure**: the kernel took a bad memory page offline;
- **NMI** from hardware (SERR/IOCK, "unknown reason").

Python 3.8+ (standard library only), systemd 247+. Tested on Ubuntu 26.04 and works on any distribution with
systemd-journald (Debian, Fedora, Rocky/Alma).

## ⚙️ How it works

- One `journalctl -f -o json _TRANSPORT=kernel` process. Not `-k`: it implies `-b`, and lines written by the
  previous boot right before a crash matter too.
- The kernel writes one error as a burst of lines. Lines with gaps ≤ 3 s form **one event → one message**
  (up to 25 lines).
- **Loud** (with sound): uncorrected errors (fatal, UE, PCC, Memory failure) and unclear ones. **Silent**: corrected
  ones (CE, Corrected, Deferred) and likely false ones (below).
- **Rate limit:** one category (mce, edac, aer, apei, memory, nmi) at most once per 10 minutes. The rest is counted
  and sent as one summary "+ N more events like this".
- **Cursor:** the position in the journal is saved, so after a restart or reboot the service reads what it missed.
  The first start begins at "now". To look at the past: `hw-error-notify scan --since -30d`.
- **No connection to Telegram** (a network outage, a blocked API) → the message waits in a queue (up to 30, retried
  every 5 minutes, survives restarts) and is sent later marked "⏳ delayed".

### 🟡 Known false MCE on AMD Zen 3 (kernels 6.18–7.0)

On Zen 3 desktop CPUs (e.g. Ryzen 5000) the shared MCA banks exist only on CPU 0. Recent kernels also poll these
banks on the other cores, read garbage and log it as an error, for example:

```
[Hardware Error]: System Fatal error.
[Hardware Error]: CPU:1 (19:21:2) MC25_STATUS[Over|UE|MiscV|AddrV|PCC|SyndV|-|Poison|Scrub]: 0xffff8d0cad889a00
[Hardware Error]: IPID: 0x0000000000000000, Syndrome: 0x0000000000000000
[Hardware Error]: Bank 25 is reserved.
```

The machine keeps running. The bank doesn't exist on that core (IPID = 0), and the "status" looks like a kernel
pointer. A fix was proposed upstream: "x86/mce/amd: Don't poll unpopulated SMCA banks" (November 2026). Such events
are still sent, but **silently** and with a note "looks like a false kernel record". It's worth worrying if records
with a non-zero IPID appear, or freezes and reboots.

## 💬 Telegram

The bot and chat come from `/etc/container-notify.env` (the format of
[container-notify](https://github.com/play4cake/container-notify)), owned by root, mode `600`:

```bash
TG_BOT_TOKEN=123456789:AA...
TG_CHAT_ID=-1001234567890
HOST_LABEL=my-pc            # machine name in the message (default: hostname)
#TG_THREAD_ID=42           # topic in a forum chat (optional)
#TG_API_URL=https://...    # your own Bot API address / relay (optional, https only)
```

The file is **parsed as text, never sourced**. The service gets it through systemd `LoadCredential`.

## 📁 Files

| File | What |
| --- | --- |
| `hw-error-notify` | the script → `/usr/local/sbin` |
| `hw-error-notify.service` | the systemd service |
| `install.sh` | install / test / selftest / scan / status / log / uninstall (on the machine, as root) |
| `deploy.sh` | from your workstation over ssh: `./deploy.sh root@host… <command>` |
| `tests/test_hw_error_notify.py` | tests with stub journalctl and Telegram |

## 🚀 Install

```bash
sudo ./install.sh install      # install and start the service
sudo ./install.sh test         # a test message to Telegram (bot and chat)
sudo ./install.sh selftest     # a test line into the kernel log → service → Telegram (the whole chain)
./deploy.sh root@pc1 root@pc2 install    # or to several machines over ssh
```

`install` refuses to go on without the bot file: otherwise systemd would not start the service.

## 🧰 Commands

```bash
sudo hw-error-notify scan --since -30d   # what would have been sent in 30 days (sends nothing)
journalctl -u hw-error-notify            # what the service did
sudo ./install.sh status | log
```

## ✅ Tests

```bash
python3 -X dev -m unittest discover -s tests -v
```

21 tests, no root needed. The real journal, `/dev/kmsg` and Telegram are not touched: journalctl is a fake script,
Telegram is a local HTTP stub. They check: matching and ignoring boot noise; grouping by gaps and PCIe AER
continuation lines; severity and the false Zen 3 record; HTML escaping and long events; the bot file (not executed,
owner and mode, token and chat format, `TG_API_URL`, systemd credentials); retries; the rate limit and summary; the
queue surviving a restart; the full `watch` run with cursor resume and no token in the log; `scan`; `selftest`.
CI also runs ShellCheck.

## ↩️ Undo

```bash
sudo ./install.sh uninstall
```

The cursor and queue stay in `/var/lib/private/hw-error-notify` (remove by hand if not needed).

## 🔒 Safety

See [SECURITY.md](SECURITY.md): an unprivileged `DynamicUser`, read-only journal access, strict sandbox, the token
never goes to the log.

## 📄 License

[MIT](LICENSE)

---

<a id="russian"></a>

# 🩺 hw-error-notify

Небольшая служба systemd: следит за журналом ядра и сразу шлёт в Telegram **аппаратные ошибки** — чтобы не найти их
случайно через несколько недель:

- **MCE** — машинная проверка процессора (`[Hardware Error]`, `mce:`): кэши, контроллер памяти, шины;
- **EDAC** — исправленные и неисправленные ошибки памяти (`EDAC MC0: 1 CE …`);
- **PCIe AER** — ошибки шины PCIe (видеокарта, NVMe, сетевые карты);
- **APEI / GHES / BERT** — ошибки, о которых сообщила прошивка, в том числе записанные до перезагрузки;
- **Memory failure** — ядро изолировало повреждённую страницу памяти;
- **NMI** от железа (SERR/IOCK, «unknown reason»).

Python 3.8+ (только стандартная библиотека), systemd 247+. Проверено на Ubuntu 26.04, работает в любом дистрибутиве
с systemd-journald (Debian, Fedora, Rocky/Alma).

## ⚙️ Как работает

- Один процесс `journalctl -f -o json _TRANSPORT=kernel`. Не `-k`: он включает `-b`, а строки прошлой загрузки,
  записанные прямо перед сбоем, тоже нужны.
- Ядро пишет одну ошибку пачкой строк. Строки с промежутком ≤ 3 с — **одно событие → одно сообщение** (до 25 строк).
- **Громко** (со звуком) — неисправленные (fatal, UE, PCC, Memory failure) и непонятные. **Без звука** —
  исправленные (CE, Corrected, Deferred) и похожие на ложные (ниже).
- **Лимит:** одна категория (mce, edac, aer, apei, memory, nmi) — не чаще раза в 10 минут; остальное считается и
  приходит одной сводкой «+ ещё N таких же событий».
- **Курсор:** место в журнале сохраняется — после перезапуска и перезагрузки служба дочитывает пропущенное. Первый
  запуск — с текущего момента. Посмотреть прошлое: `hw-error-notify scan --since -30d`.
- **Нет связи с Telegram** (сбой сети, заблокированный API) — сообщение ждёт в очереди (до 30 шт., повтор раз
  в 5 минут, переживает перезапуск) и уходит позже с пометкой «⏳ задержано».

### 🟡 Известный ложный MCE на AMD Zen 3 (ядра 6.18–7.0)

На настольных Zen 3 (например, Ryzen 5000) общие банки MCA есть только у CPU 0. Новые ядра опрашивают эти банки и на
остальных ядрах, читают мусор и пишут его как ошибку (пример — выше, в английской части). Машина продолжает работать,
банка на этом ядре нет (IPID = 0), а «статус» похож на указатель ядра. Исправление предложено в ядро: «x86/mce/amd:
Don't poll unpopulated SMCA banks» (ноябрь 2026). Такие события тоже присылаются, но **без звука** и с пометкой
«похоже на ложную запись ядра». Тревожно — если появятся записи с ненулевым IPID, зависания или перезагрузки.

## 💬 Telegram

Бот и чат — из `/etc/container-notify.env` (формат [container-notify](https://github.com/play4cake/container-notify)),
владелец root, права `600`: `TG_BOT_TOKEN`, `TG_CHAT_ID`, `HOST_LABEL`, необязательные `TG_THREAD_ID` и `TG_API_URL`
(свой адрес Bot API / ретранслятор, только https). Файл **разбирается как текст и не выполняется**, служба получает его
через `LoadCredential` systemd.

## 🚀 Установка и команды

```bash
sudo ./install.sh install      # установить и запустить службу
sudo ./install.sh test         # проверочное сообщение в Telegram
sudo ./install.sh selftest     # строка в журнал ядра → служба → Telegram (вся цепочка)
./deploy.sh root@pc1 root@pc2 install    # или на несколько машин по ssh
sudo hw-error-notify scan --since -30d   # что нашлось бы за 30 дней (ничего не отправляет)
journalctl -u hw-error-notify            # ход работы службы
sudo ./install.sh uninstall              # откат (курсор и очередь остаются в /var/lib/private/hw-error-notify)
```

## ✅ Тесты

`python3 -X dev -m unittest discover -s tests -v` — 21 тест без root; настоящие журнал, `/dev/kmsg` и Telegram не
трогаются (поддельный journalctl и локальная заглушка Telegram). В CI ещё ShellCheck.

## 🔒 Безопасность

[SECURITY.md](SECURITY.md): `DynamicUser` без прав, журнал только на чтение, строгая песочница, токен не попадает в
журнал.

## 📄 Лицензия

[MIT](LICENSE)
