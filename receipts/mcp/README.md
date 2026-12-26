# Почтовые чеки / Mail Receipts MCP

Приватный сервер MCP и общий парсер для Gmail и Яндекс Почты, используемый
финансовым ботом. Действия MCP только на чтение; бот сам обрабатывает новые
чековые письма через тот же парсер на VPS, раз в час, без LLM и без запросов
из ChatGPT. Никаких публичных входящих портов.

| Инструмент | Источник |
|---|---|
| `search_receipts(start_date,end_date,limit,offset,include_items)` | Яндекс, INBOX |
| `search_gmail_receipts(start_date,end_date,limit,offset,include_items)` | Gmail, All Mail (включая архив, кроме спама и корзины) |

Даты YYYY-MM-DD включительно, не более 366 дней, страницы до 20 писем.
Между страницами и почтовыми ящиками дедупликация по ФН/ФД/ФПД.
Письма читаются только у известных отправителей после проверки точного From,
по IMAP TLS с READONLY и BODY.PEEK, без переходов по ссылкам, изменения писем
и чтения произвольной корреспонденции. Неизвестный формат или счёт без оплаты
не превращается в расход. Код поддерживает известные форматы Билайн ОФД,
Магнит, OFD.ru, Такском, Яндекс ОФД, Первый ОФД, Saby и O-Data.
Новые отправители или форматы требуют проверки и явного расширения allowlist.

## Структура

- `server.py` — оба MCP-инструмента и детерминированный парсер.
- `test_server.py` — синтетические проверки, без реальных чеков.
- `requirements.txt` — зафиксированная версия SDK.
- `install_vps.sh` — установка кода, отдельного пользователя и среды на чистом VPS.
- `set_credentials.py` — отдельно сохранить пароль приложения Яндекс.
- `configure_gmail.py` — интерактивная авторизация Gmail, проверка TLS и All Mail.
- `configure_vps.py`, `configure.sh` — настройка личного Secure MCP Tunnel.
- `yandex-receipts-tunnel.service` — постоянная systemd-служба туннеля.

Исторические названия каталогов и unit-файла сохранены для совместимости
с существующими установками. Отображаемое название плагина — «Почтовые чеки».
Никаких ключей, реальных паролей, созданных профилей, писем или данных SQLite
в Git не должно быть.

## 1. Установить на новый VPS (Ubuntu/Debian с systemd)

Выполнить из клонированного репозитория на VPS с правами администратора.
На уже работающем сервере не запускать установку поверх активной службы.

```sh
sudo apt update
sudo apt install python3 python3-venv ca-certificates curl
git clone https://github.com/auburn2025/finance-assistant-bot.git
cd finance-assistant-bot
```

Скачать официальный `tunnel-client` для архитектуры VPS с
[репозитория релизов OpenAI](https://github.com/openai/tunnel-client/releases).
Проверить версию, архитектуру и опубликованную контрольную сумму; распаковать
исполняемый файл. Не скачивать и не запускать неподтверждённый бинарный файл.
Передать путь к этому проверенному исполняемому файлу:

```sh
sudo sh receipts/mcp/install_vps.sh /path/to/verified/tunnel-client
sudo /opt/yandex-receipts-mcp/tunnel-client --version
```

Если нужна только автономная обработка чеков на VPS без подключения ChatGPT,
можно выполнить `install_vps.sh` без бинарника. Установщик не запускает службу
и не создаёт/перезаписывает почтовые credentials или ключи.

## 2. Подключить Яндекс Почту

В Яндекс ID включить пароль приложения для Почты, разрешить IMAP в настройках
почтового ящика согласно [инструкции Яндекса](https://www.yandex.ru/support/yandex-360/customers/mail/ru/mail-clients/others).
Не использовать обычный пароль аккаунта. Подключение только по TLS.

В интерактивном терминале на VPS или по SSH с ключом `-t`:

```sh
sudo -u yandex-mcp env YANDEX_RECEIPTS_CREDENTIALS=/var/lib/yandex-receipts-mcp/credentials.json \
  /opt/yandex-receipts-mcp/.venv/bin/python -B /opt/yandex-receipts-mcp/set_credentials.py
```

Можно пропустить отдельную команду при настройке туннеля: `configure.sh` сам
спросит адрес и пароль Яндекса, если credentials отсутствуют. Пароль вводится
скрытно. Он сохраняется в JSON с правами 0600; существующий файл не заменяется
автоматически.

## 3. Подключить Gmail

В личном аккаунте Google включить двухэтапную аутентификацию и создать
[пароль приложения](https://myaccount.google.com/apppasswords)
([инструкция Google](https://support.google.com/accounts/answer/185833?hl=ru)).
Доступ IMAP в личном Gmail включён; приложение использует All Mail для архивных писем.

```sh
sudo -u yandex-mcp /opt/yandex-receipts-mcp/.venv/bin/python -B \
  /opt/yandex-receipts-mcp/configure_gmail.py
```

Для удалённого запуска, заменив адрес VPS на свой:

```sh
ssh -t user@VPS 'sudo -u yandex-mcp /opt/yandex-receipts-mcp/.venv/bin/python -B /opt/yandex-receipts-mcp/configure_gmail.py'
```

После скрытого ввода отдельного 16-символьного пароля скрипт проверяет
IMAP login TLS и открытие All Mail только на чтение, затем сохраняет
`/var/lib/yandex-receipts-mcp/gmail-credentials.json` (0600).
Пароль приложения технически обладает более широким доступом, чем код
парсера; не помещать его в Git, команды, журналы или чат.
Для обновления credentials повторить интерактивную проверку только при
необходимости. Отзыв пароля приложения прекращает доступ.

## 4. Подключить MCP к ChatGPT через личный туннель

Если нужен только финансовый бот, этот шаг необязателен. Для ChatGPT:

1. Создать **личный** Secure MCP Tunnel в
   [настройках OpenAI Platform](https://platform.openai.com/settings/organization/tunnels).
   Связать с нужным личным workspace. Создать отдельный runtime key
   с минимальными разрешениями Tunnels Read + Use, сроком действия по выбору.
   Не давать ему доступ к платным модельным API.
2. В интерактивном терминале выполнить:

```sh
sudo /opt/yandex-receipts-mcp/configure.sh
sudo systemctl status yandex-receipts-tunnel.service --no-pager
curl -fsS http://127.0.0.1:18765/healthz
curl -fsS http://127.0.0.1:18765/readyz
```

   Скрипт проверяет вход Яндекс, запрашивает runtime key и идентификатор
   созданного туннеля, выполняет `tunnel-client init` и `doctor`, затем
   включает службу. Ключ и профиль хранятся только в `/var/lib/yandex-receipts-mcp`.
   [Официальное руководство OpenAI](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).
3. В ChatGPT открыть настройки плагинов, включить режим разработчика,
   добавить пользовательский MCP через «Туннель», выбрать ранее созданный
   личный туннель, задать название «Почтовые чеки» и описание read-only.
   После обновления кода использовать «Обновить инструменты». Проверить
   два имени инструментов на странице плагина/в новом чате.
4. Выполнить один небольшой безопасный read-only запрос за недавний
   период через существующий инструмент. Не запрашивать весь год одним MCP
   вызовом: большие пакеты обрабатывает автономный worker, не GPT.

Режим stdio использует TLS-туннель OpenAI через исходящее соединение; health
слушает только loopback. Никаких новых входящих портов, публикации credentials
или изменения firewall не требуется. Авторизация почты остаётся отдельной
от авторизации ChatGPT.

## 5. Автоматический импорт в финансовый бот

После установки бота и проверки импорта на копии SQLite включить только
нужные timer-файлы из `deployment/`. Их настройка описана в [README бота](../../README.md).
Рабочие службы:

```sh
sudo install -m 0644 deployment/yandex-receipt-poll.service deployment/yandex-receipt-poll.timer /etc/systemd/system/
sudo install -m 0644 deployment/gmail-receipt-poll.service deployment/gmail-receipt-poll.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now yandex-receipt-poll.timer gmail-receipt-poll.timer
sudo systemctl start yandex-receipt-poll.service gmail-receipt-poll.service
systemctl list-timers yandex-receipt-poll.timer gmail-receipt-poll.timer
```

Оба процесса пишут отдельные UID-курсоры и структурированные файлы в общую
private spool. Бот получает только read-only mount spool через
`docker-compose.receipts.yml`, сохраняет позиции, сверяет оплаты и
исключает дубли. При неполных чеках или неоднозначном совпадении — проверка,
без добавления расхода. Запускать compose override и timer после отдельного
согласования боевой установки и dry-run.

## 6. Проверки, обновления, восстановление

Локально, без почты и ключей:

```sh
cd receipts/mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -B -m unittest -v
```

На VPS проверить права и здоровье, не печатая содержимое секретов:

```sh
sudo stat -c '%a %U:%G %n' /var/lib/yandex-receipts-mcp/credentials.json /var/lib/yandex-receipts-mcp/gmail-credentials.json /var/lib/yandex-receipts-mcp/runtime.key
systemctl is-active yandex-receipts-tunnel.service
curl -fsS http://127.0.0.1:18765/readyz
systemctl show yandex-receipt-poll.service gmail-receipt-poll.service -p Result -p ExecMainStatus
```

При обновлении сделать отдельную резервную копию только кода и консистентную
SQLite backup-копию финансовой базы; тестировать новые файлы в отдельной
stage-папке, затем установить с исходными правами и перезапустить только
MCP-службу. При неуспешной проверке readiness вернуть предыдущие файлы,
повторить запуск. Не перезаписывать state/profile/credentials и не отзывать
ключи без явного согласования. После изменения инструментов обновить их
список в настройках плагина. Таймеры продолжают читать тот же parser при
следующем запуске. Для отключения туннеля: `sudo systemctl disable --now yandex-receipts-tunnel.service`.
Для остановки автономного импорта отключить оба соответствующих timer;
существующая база, чеки и курсоры остаются без изменений.

Если изменился только пароль почты, перенастройте соответствующий локальный
файл и проверьте соединение; пароль никогда не передавайте через аргументы,
в командном логе или в чат.
