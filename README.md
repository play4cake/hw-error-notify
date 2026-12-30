<p align="center"><img src="docs/banner.png" alt="hw-error-notify" width="100%"></p>

<p align="center"><a href="#english">🇬🇧 English</a> · <a href="#russian">🇷🇺 Русский</a></p>

<p align="center">
  <a href="https://github.com/play4cake/hw-error-notify/releases"><img src="https://img.shields.io/github/v/release/play4cake/hw-error-notify?style=flat-square&amp;color=7cc4ff&amp;labelColor=231b4a" alt="Release"></a>
  <a href="https://github.com/play4cake/hw-error-notify/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/play4cake/hw-error-notify/ci.yml?branch=main&amp;label=CI&amp;style=flat-square&amp;labelColor=231b4a" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/play4cake/hw-error-notify?style=flat-square&amp;color=a99be0&amp;labelColor=231b4a" alt="License: MIT"></a>
  <img src="docs/badges/kernel-errors.svg" alt="MCE EDAC AER APEI">
  <img src="docs/badges/systemd.svg" alt="systemd service">
  <img src="docs/badges/python.svg" alt="Python 3.8+, standard library only">
  <img src="docs/badges/telegram-alerts.svg" alt="Telegram alerts">
</p>

<a id="contents"></a>

## 📖 Contents · Содержание

| 🇬🇧 English | 🇷🇺 Русский |
| --- | --- |
| [⚙️ How it works](#en-how) | [⚙️ Как работает](#ru-how) |
| [💬 Telegram](#en-telegram) | [💬 Telegram](#ru-telegram) |
| [📁 Files](#en-files) | [📁 Файлы](#ru-files) |
| [🚀 Install](#en-install) | [🚀 Установка](#ru-install) |
| [🧰 Commands](#en-commands) | [🧰 Команды](#ru-commands) |
| [✅ Tests](#en-tests) | [✅ Тесты](#ru-tests) |
| [↩️ Undo](#en-undo) | [↩️ Откат](#ru-undo) |
| [🔒 Safety](#en-safety) | [🔒 Безопасность](#ru-safety) |
| [📄 License](#en-license) | [📄 Лицензия](#ru-license) |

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

Python 3.8+ (standard library only), systemd 247+ (Ubuntu 22.04+, Debian 12+, Fedora, Rocky/Alma 9+; `install`
checks it). Tested on Ubuntu 26.04; CI runs the tests on Python 3.8 and on the runner's current Python.

<p align="center"><img src="docs/messages-errors.png" alt="Telegram messages: a corrected memory error (EDAC) and a corrected PCIe error (AER) without sound, a fatal firmware error (APEI) and a bad memory page with sound" width="75%"><br><sub>Corrected errors come without sound (🔕), uncorrected ones with sound (messages are in Russian; example data)</sub></p>

<a id="en-how"></a>
## ⚙️ How it works

<p align="center"><img src="docs/how-it-works.png" alt="How it works: kernel errors, systemd journal, matching, grouping into one event, severity, rate limit, optional alert gateway, Telegram, queue and state on disk" width="100%"></p>

- One `journalctl -f -o json _TRANSPORT=kernel` process. Not `-k`: it implies `-b`, and lines written by the
  previous boot right before a crash matter too.
- The kernel writes one error as a burst of lines. Lines with gaps ≤ 3 s make **one event and one message**
  (up to 25 lines and about 3000 characters; Telegram's limit is 4096). An error storm is cut into events of at most
  200 lines or 30 seconds.
- **Loud** (with sound): uncorrected errors (fatal, UE, PCC, Memory failure) and unclear ones. **Silent**: corrected
  ones (CE, Corrected, Correctable, Deferred) and likely false ones (below).
- **Rate limit:** one category and severity (for example `aer:corrected`, `edac:fatal`) at most once per 10 minutes,
  so an uncorrected error never waits behind corrected ones. The rest is counted and sent as one summary
  "+ N more events like this"; held-back events are kept on disk.
- **Only real kernel messages count.** A line must start with the prefix of a kernel subsystem (`mce:`,
  `[Hardware Error]`, `EDAC MC0:`, `<driver> <PCI address>: AER:` …), and kernel lines that carry user-controlled
  text (`name[pid]: segfault at … in file`) are ignored, so a local user can't fake an alert with a process or file
  name.
- **Cursor:** the position in the journal is saved, so after a restart or reboot the service reads what it missed.
  The first start begins at "now". To look at the past: `hw-error-notify scan --since -30d`.
- **No connection to Telegram** (a network outage, a blocked API): the message waits in a queue (up to 30, retried
  every 5 minutes, survives restarts) and is sent later marked "⏳ delayed".
- **Telegram answers with an error:**
  - 400 or 413 about the message itself (bad or too long text): it is logged and dropped, so it can't block the queue;
  - 401, 403, 404 or a 400 about the bot setup ("chat not found", "thread not found", the group upgraded to a
    supergroup): the message stays queued until the bot is fixed. The usual reasons are a revoked or mistyped token, a
    mistyped chat or a bot removed from the chat;
  - 429: the service waits `retry_after`.
- **A broken cursor** (for example cut by a power loss) makes journalctl fail at once; the service then forgets the
  cursor and continues from "now" instead of restarting forever.

### 🟡 Known false MCE on AMD Zen 3 (kernels 6.18–7.0)

On Zen 3 desktop CPUs (e.g. Ryzen 5000) the shared MCA banks exist only on CPU 0. Recent kernels also poll these
banks on the other cores, read garbage and log it as an error, for example:

```
[Hardware Error]: System Fatal error.
[Hardware Error]: CPU:1 (19:21:2) MC25_STATUS[Over|UE|MiscV|AddrV|PCC|SyndV|-|Poison|Scrub]: 0xffff888812345600
[Hardware Error]: IPID: 0x0000000000000000, Syndrome: 0x0000000000000000
[Hardware Error]: Bank 25 is reserved.
```

The machine keeps running. The bank doesn't exist on that core (IPID = 0), and the "status" looks like a kernel
pointer. A fix was proposed upstream: ["x86/mce/amd: Don't poll unpopulated SMCA banks"](https://lists.openwall.net/linux-kernel/2026/11/07/775)
(November 2026, not merged yet at the time of writing).

Such events are still sent, but **silently** and with a note "looks like a false kernel record". It's worth worrying if
records with a non-zero IPID appear, or freezes and reboots.

<p align="center"><img src="docs/messages-special.png" alt="Telegram messages: a likely false Zen 3 record with an explanation, a summary of 14 more PCIe events, a fatal error delivered late" width="75%"><br><sub>A likely false record, a summary after the rate limit, a message delayed by an outage (example data)</sub></p>

<a id="en-telegram"></a>
## 💬 Telegram

The bot and chat come from `/etc/container-notify.env` (the format of
[container-notify](https://github.com/play4cake/container-notify)), owned by root, mode `600`:

```bash
TG_BOT_TOKEN=123456789:AA...
TG_CHAT_ID=-1001234567890
HOST_LABEL=my-pc
```

- `TG_BOT_TOKEN`, `TG_CHAT_ID`: the bot and the chat, required.
- `HOST_LABEL`: machine name in the message, by default the hostname.
- `TG_THREAD_ID`: topic in a forum chat, for example `42`, optional.
- `TG_API_URL`: your own Bot API address or relay, optional, https only. The relay sees the bot token: use only one you
  trust.

The file is **parsed as text, never sourced**; a trailing `# comment` is not part of the value. The service gets it
through systemd `LoadCredential`.

**Optional alert gateway (1.1.0).** If `/etc/telegram-visord.env` (root, `600`) exists, messages go to your own
alert gateway instead of Telegram:

```bash
TV_URL=https://alerts.example.org
TV_TOKEN=...
TV_FALLBACK_AFTER=600
```

- `TV_URL`: address of the gateway. The service sends POST `${TV_URL}/v1/send` with JSON: `service`, `text`, `level`,
  `silent`, `ts`.
- `TV_TOKEN`: the key, sent as `Authorization: Bearer`.
- `TV_FALLBACK_AFTER`: if the gateway is down longer than this many seconds, the message goes straight to Telegram; `0`
  means only wait.

The gateway adds its own footer. If it rejects the request or the key, the message goes straight to Telegram.

Without the file nothing changes. This needs systemd 250+ (the fallback credential `SetCredential=visord.env:#`); on
older systemd `install.sh` leaves these lines out.

<a id="en-files"></a>
## 📁 Files

| File | What |
| --- | --- |
| `hw-error-notify` | the script, goes to `/usr/local/sbin` |
| `hw-error-notify.service` | the systemd service |
| `install.sh` | install / test / selftest / scan / status / log / uninstall (on the machine, as root) |
| `deploy.sh` | from your workstation over ssh: `./deploy.sh root@host… <command>` |
| `tests/test_hw_error_notify.py` | tests with stub journalctl and Telegram |

<a id="en-install"></a>
## 🚀 Install

Install and start the service:

```bash
sudo ./install.sh install
```

Check it:

```bash
sudo ./install.sh test
sudo ./install.sh selftest
```

- `test` sends a test message to Telegram and so checks the bot and the chat.
- `selftest` writes a test line into the kernel log and checks the whole chain: kernel log, service, Telegram.

Or install it on several machines over ssh:

```bash
./deploy.sh root@pc1 root@pc2 install
```

`install` refuses to go on without the bot file: otherwise systemd would not start the service.

<p align="center"><img src="docs/terminal-install.svg" alt="Animated terminal: install.sh install, test, selftest and the log of the service" width="90%"><br><sub>Install, a test message, a self-test of the whole chain (output is in Russian). A still frame: <a href="docs/terminal-install.png">terminal-install.png</a></sub></p>

<a id="en-commands"></a>
## 🧰 Commands

Events found in the last 30 days. Nothing is sent, the rate limit and the queue are not used:

```bash
sudo hw-error-notify scan --since -30d
```

What the service did:

```bash
journalctl -u hw-error-notify
```

Its state and its log through the installer:

```bash
sudo ./install.sh status
sudo ./install.sh log
```

<p align="center"><img src="docs/terminal-scan.png" alt="Terminal: scan shows four events of the last 30 days, the service log shows a held-back event and a message that waited in the queue" width="95%"><br><sub><code>scan</code> and the log of the service: the rate limit and the queue at work (example data)</sub></p>

<a id="en-tests"></a>
## ✅ Tests

```bash
python3 -X dev -m unittest discover -s tests -v
```

42 tests, no root needed. The real journal, `/dev/kmsg` and Telegram are not touched: journalctl is a fake script,
Telegram is a local HTTP stub. They check:

- matching, boot noise and forged lines (process and file names);
- grouping by gaps, PCIe AER continuation lines (old and new wording) and error storms;
- severity and the false Zen 3 record;
- HTML escaping and the Telegram length limit;
- the bot file: not executed, owner and mode, token and chat format, trailing comments, `TG_API_URL`, systemd
  credentials;
- retries, `retry_after`, rejected messages and broken replies;
- the rate limit by severity and its summary surviving a restart, the queue;
- the full `watch` run with cursor resume, a broken cursor and a clean stop;
- `scan` and `selftest`.

CI runs them on Python 3.8 and the current Python, plus ShellCheck.

<a id="en-undo"></a>
## ↩️ Undo

```bash
sudo ./install.sh uninstall
```

The cursor and queue stay in `/var/lib/private/hw-error-notify` (remove by hand if not needed).

<a id="en-safety"></a>
## 🔒 Safety

See [SECURITY.md](SECURITY.md): an unprivileged `DynamicUser`, read-only journal access, strict sandbox, the token
never goes to the log.

<a id="en-license"></a>
## 📄 License

[MIT](LICENSE)

---

<a id="russian"></a>

# 🩺 hw-error-notify

Небольшая служба systemd: следит за журналом ядра и сразу шлёт в Telegram **аппаратные ошибки**, чтобы вы не нашли их
случайно через несколько недель:

- **MCE**: машинная проверка процессора (`[Hardware Error]`, `mce:`), то есть кэши, контроллер памяти, шины;
- **EDAC**: исправленные и неисправленные ошибки памяти (`EDAC MC0: 1 CE …`);
- **PCIe AER**: ошибки шины PCIe (видеокарта, NVMe, сетевые карты);
- **APEI / GHES / BERT**: ошибки, о которых сообщила прошивка, в том числе записанные до перезагрузки;
- **Memory failure**: ядро изолировало повреждённую страницу памяти;
- **NMI** от железа (SERR/IOCK, «unknown reason»).

Python 3.8+ (только стандартная библиотека), systemd 247+ (Ubuntu 22.04+, Debian 12+, Fedora, Rocky/Alma 9+;
`install` это проверяет). Проверено на Ubuntu 26.04; CI запускает тесты на Python 3.8 и текущем Python.

<p align="center"><img src="docs/messages-errors.png" alt="Сообщения Telegram: исправленная ошибка памяти (EDAC) и исправленная ошибка PCIe (AER) без звука, фатальная ошибка от прошивки (APEI) и повреждённая страница памяти со звуком" width="75%"><br><sub>Исправленные ошибки приходят без звука (🔕), неисправленные со звуком (данные вымышленные)</sub></p>

<a id="ru-how"></a>
## ⚙️ Как работает

<p align="center"><img src="docs/how-it-works.png" alt="Как работает: ошибки ядра, журнал systemd, отбор строк, сборка в одно событие, тяжесть, лимит, необязательный шлюз алертов, Telegram, очередь и состояние на диске" width="100%"></p>

- Один процесс `journalctl -f -o json _TRANSPORT=kernel`. Не `-k`: он включает `-b`, а строки прошлой загрузки,
  записанные прямо перед сбоем, тоже нужны.
- Ядро пишет одну ошибку пачкой строк. Строки с промежутком ≤ 3 с складываются в **одно событие и одно сообщение** (до
  25 строк и около 3000 символов; предел Telegram 4096). Шторм ошибок режется на события по 200 строк или 30 секунд.
- **Громко** (со звуком) приходят неисправленные (fatal, UE, PCC, Memory failure) и непонятные. **Без звука** приходят
  исправленные (CE, Corrected, Correctable, Deferred) и похожие на ложные (ниже).
- **Лимит:** одна категория и тяжесть (например, `aer:corrected`, `edac:fatal`) не чаще раза в 10 минут, поэтому
  неисправленная ошибка не ждёт за исправленными. Остальное считается и приходит одной сводкой «+ ещё N таких же
  событий»; отложенное хранится на диске.
- **Считаются только настоящие сообщения ядра.** Строка должна начинаться с префикса подсистемы ядра (`mce:`,
  `[Hardware Error]`, `EDAC MC0:`, `<драйвер> <адрес PCI>: AER:` …), а строки ядра с текстом пользователя
  (`имя[pid]: segfault at … in файл`) пропускаются, поэтому подделать тревогу именем процесса или файла нельзя.
- **Курсор:** место в журнале сохраняется, и после перезапуска или перезагрузки служба дочитывает пропущенное. Первый
  запуск начинается с текущего момента. Посмотреть прошлое: `hw-error-notify scan --since -30d`.
- **Нет связи с Telegram** (сбой сети, заблокированный API): сообщение ждёт в очереди (до 30 штук, повтор раз в
  5 минут, переживает перезапуск) и уходит позже с пометкой «⏳ задержано».
- **Telegram ответил ошибкой:**
  - 400 или 413 про само сообщение (кривой или слишком длинный текст): оно пишется в журнал и пропускается, очередь не
    держит;
  - 401, 403, 404 или 400 про настройку бота («chat not found», «thread not found», группа стала супергруппой):
    сообщение ждёт в очереди, пока бота не починят. Обычно причина в отозванном токене, опечатке в токене или чате или в
    том, что бота убрали из чата;
  - 429: служба ждёт `retry_after`.
- **Битый курсор** (например, оборванный при отключении питания): journalctl сразу падает, а служба забывает курсор и
  продолжает с текущего момента, а не перезапускается бесконечно.

### 🟡 Известный ложный MCE на AMD Zen 3 (ядра 6.18–7.0)

На настольных Zen 3 (например, Ryzen 5000) общие банки MCA есть только у CPU 0. Новые ядра Linux опрашивают эти банки и
на остальных ядрах процессора, читают мусор и пишут его как ошибку, например:

```
[Hardware Error]: System Fatal error.
[Hardware Error]: CPU:1 (19:21:2) MC25_STATUS[Over|UE|MiscV|AddrV|PCC|SyndV|-|Poison|Scrub]: 0xffff888812345600
[Hardware Error]: IPID: 0x0000000000000000, Syndrome: 0x0000000000000000
[Hardware Error]: Bank 25 is reserved.
```

Машина продолжает работать. Банка на этом ядре нет (IPID = 0), а «статус» похож на указатель ядра. Исправление
предложено в Linux: [«x86/mce/amd: Don't poll unpopulated SMCA banks»](https://lists.openwall.net/linux-kernel/2026/11/07/775)
(ноябрь 2026, на момент написания ещё не принято).

Такие события тоже присылаются, но **без звука** и с пометкой «похоже на ложную запись ядра». Беспокоиться стоит, если
появятся записи с ненулевым IPID, зависания или перезагрузки.

<p align="center"><img src="docs/messages-special.png" alt="Сообщения Telegram: похожая на ложную запись Zen 3 с пояснением, сводка о ещё 14 событиях PCIe, фатальная ошибка, доставленная с задержкой" width="75%"><br><sub>Похоже на ложную запись, сводка после лимита, задержанное сообщение (данные вымышленные)</sub></p>

<a id="ru-telegram"></a>
## 💬 Telegram

Бот и чат берутся из `/etc/container-notify.env` (формат
[container-notify](https://github.com/play4cake/container-notify)), владелец root, права `600`:

```bash
TG_BOT_TOKEN=123456789:AA...
TG_CHAT_ID=-1001234567890
HOST_LABEL=my-pc
```

- `TG_BOT_TOKEN`, `TG_CHAT_ID`: бот и чат, обязательны.
- `HOST_LABEL`: имя машины в сообщении, по умолчанию имя хоста.
- `TG_THREAD_ID`: тема в чате-форуме, например `42`, по желанию.
- `TG_API_URL`: свой адрес Bot API или ретранслятор, по желанию, только https. Ретранслятор видит токен бота: берите
  только тот, которому доверяете.

Файл **разбирается как текст и не выполняется**; `# комментарий` в конце строки не входит в значение. Служба получает
его через `LoadCredential` systemd.

**Свой шлюз алертов (1.1.0, по желанию).** Если есть `/etc/telegram-visord.env` (root, `600`), сообщения идут в ваш
шлюз алертов, а не в Telegram:

```bash
TV_URL=https://alerts.example.org
TV_TOKEN=...
TV_FALLBACK_AFTER=600
```

- `TV_URL`: адрес шлюза. Служба шлёт POST `${TV_URL}/v1/send` с JSON: `service`, `text`, `level`, `silent`, `ts`.
- `TV_TOKEN`: ключ, передаётся как `Authorization: Bearer`.
- `TV_FALLBACK_AFTER`: если шлюз недоступен дольше этого числа секунд, сообщение уходит прямо в Telegram; `0` означает
  только ждать.

Подпись под сообщением ставит шлюз. Если он отверг запрос или ключ, сообщение уходит прямо в Telegram.

Если файла нет, ничего не меняется. Нужен systemd 250+ (запасное значение `SetCredential=visord.env:#`); на более
старом `install.sh` эти строки не ставит.

<a id="ru-files"></a>
## 📁 Файлы

| Файл | Что это |
| --- | --- |
| `hw-error-notify` | сам скрипт, попадает в `/usr/local/sbin` |
| `hw-error-notify.service` | служба systemd |
| `install.sh` | install / test / selftest / scan / status / log / uninstall (на машине, от root) |
| `deploy.sh` | с вашего компьютера по ssh: `./deploy.sh root@host… <команда>` |
| `tests/test_hw_error_notify.py` | тесты с поддельными journalctl и Telegram |

<a id="ru-install"></a>
## 🚀 Установка

Установить и запустить службу:

```bash
sudo ./install.sh install
```

Проверить:

```bash
sudo ./install.sh test
sudo ./install.sh selftest
```

- `test` шлёт проверочное сообщение в Telegram и так проверяет бота и чат.
- `selftest` пишет проверочную строку в журнал ядра и проверяет всю цепочку: журнал ядра, служба, Telegram.

Или поставить на несколько машин по ssh:

```bash
./deploy.sh root@pc1 root@pc2 install
```

Без файла с ботом `install` не продолжит: иначе systemd не запустил бы службу.

<p align="center"><img src="docs/terminal-install.svg" alt="Анимированный терминал: install.sh install, test, selftest и журнал службы" width="90%"><br><sub>Установка, проверочное сообщение, самопроверка всей цепочки. Статичный кадр: <a href="docs/terminal-install.png">terminal-install.png</a></sub></p>

<a id="ru-commands"></a>
## 🧰 Команды

События за последние 30 дней. Ничего не отправляется, лимит и очередь не участвуют:

```bash
sudo hw-error-notify scan --since -30d
```

Что делала служба:

```bash
journalctl -u hw-error-notify
```

Её состояние и журнал через установщик:

```bash
sudo ./install.sh status
sudo ./install.sh log
```

<p align="center"><img src="docs/terminal-scan.png" alt="Терминал: scan показывает четыре события за 30 дней, в журнале службы отложенное лимитом событие и сообщение, которое ждало в очереди" width="95%"><br><sub><code>scan</code> и журнал службы: работа лимита и очереди (данные вымышленные)</sub></p>

<a id="ru-tests"></a>
## ✅ Тесты

```bash
python3 -X dev -m unittest discover -s tests -v
```

42 теста, root не нужен. Настоящие журнал, `/dev/kmsg` и Telegram не трогаются: journalctl подменён скриптом, Telegram
локальной HTTP-заглушкой. Проверяется:

- отбор строк, шум при загрузке и поддельные строки (имена процессов и файлов);
- сборка по промежуткам, строки-продолжения PCIe AER (старый и новый формат) и шторм ошибок;
- тяжесть и ложная запись Zen 3;
- экранирование HTML и предел длины Telegram;
- файл бота: не выполняется, владелец и права, формат токена и чата, комментарии в конце строки, `TG_API_URL`,
  credentials systemd;
- повторы, `retry_after`, отвергнутые сообщения и битые ответы;
- лимит по тяжести и его сводка после перезапуска, очередь;
- полный прогон `watch` с продолжением по курсору, битым курсором и чистой остановкой;
- `scan` и `selftest`.

CI запускает их на Python 3.8 и текущем Python, плюс ShellCheck.

<a id="ru-undo"></a>
## ↩️ Откат

```bash
sudo ./install.sh uninstall
```

Курсор и очередь остаются в `/var/lib/private/hw-error-notify` (удалите вручную, если не нужны).

<a id="ru-safety"></a>
## 🔒 Безопасность

См. [SECURITY.md](SECURITY.md): `DynamicUser` без прав, журнал только на чтение, строгая песочница, токен не попадает в
журнал.

<a id="ru-license"></a>
## 📄 Лицензия

[MIT](LICENSE)
