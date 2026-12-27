# Security policy

## What this project touches

- **The service does not run as root.** systemd starts it as a temporary unprivileged user (`DynamicUser`) with the
  `systemd-journal` group, which only allows reading the journal (note: the whole system journal, all services, not
  only kernel messages; the service itself asks journalctl for kernel messages only). The unit adds `CapabilityBoundingSet=` (no
  capabilities), `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`,
  `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectKernelLogs`, `ProtectControlGroups`, `ProtectClock`,
  `ProtectHostname`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `RestrictNamespaces`, `RestrictRealtime`,
  `RestrictSUIDSGID`, `LockPersonality`, `MemoryDenyWriteExecute`, `SystemCallFilter=@system-service`,
  `MemoryMax=128M` and `UMask=0077`.
- **It writes** only its own state directory `/var/lib/private/hw-error-notify/`: the journal cursor, the queue
  of unsent messages (at most 30) and events held back by the rate limit (atomic writes with fsync).
- **The Telegram file** `/etc/container-notify.env` is read by systemd as root and handed to the service as a
  read-only credential (`LoadCredential`). It is **parsed as text, never sourced or run**: only `TG_BOT_TOKEN`,
  `TG_CHAT_ID`, `HOST_LABEL`, `TG_THREAD_ID` and `TG_API_URL` are taken, each checked against the expected format
  (`TG_API_URL` must be `https://`). Manual commands run by root refuse the file if it does not belong to root or is
  writable by group or others. `install.sh` checks the same before installing.
- **The bot token** is only in the path of the HTTPS request to the Bot API. Errors are logged as a type or HTTP code
  only, so the URL with the token never reaches the log. Kernel text and the machine name are HTML-escaped.
- **Network:** only the Bot API (`https://api.telegram.org` or your `TG_API_URL`). Nothing is downloaded. A relay
  set in `TG_API_URL` receives the bot token in the request path, so use only a relay you control or trust.
- **Forged alerts:** only lines that start with a kernel subsystem prefix are matched, and kernel lines carrying
  user-controlled text (process names, file names in `segfault` reports) are ignored, so an unprivileged user can't
  trigger a loud alert by naming a process `Memory failure:`. This is a best-effort filter, not a security boundary:
  root, or anyone who can write `/dev/kmsg`, can always write any kernel log line.
- **`selftest`** (root) writes one clearly marked test line to the existing `/dev/kmsg` (no create or truncate),
  and refuses when `kernel.printk_devkmsg=off` (the kernel would silently drop it).
- **`deploy.sh`** logs in over ssh as root by key (`BatchMode`), copies three files to `/root/hw-error-notify` and
  runs `install.sh` there.
- **The tests** use a fake `journalctl`, a local HTTP stub for Telegram and temporary folders. They never read the
  real bot file or journal and never write `/dev/kmsg`.

## Reporting a vulnerability

Please use GitHub's private reporting: **Security → Report a vulnerability** on this repository.
Do not open a public issue for security problems. You can expect a first answer within a week.

## Supported versions

Only the latest release.
