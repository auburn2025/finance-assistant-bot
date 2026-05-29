# finance-assistant-bot

Персональный финансовый помощник в Telegram.

## Этап 1

Минимальный Telegram Bot без базы данных и без Google Calendar.

Функции:

- `/start`
- `/help`
- `/ping`
- логирование входящих сообщений

## Установка

```bash
git clone https://github.com/auburn2025/finance-assistant-bot.git
cd finance-assistant-bot
python -m venv .venv
```

### Windows PowerShell

```powershell
.venv\Scripts\Activate.ps1
```

### Linux / macOS

```bash
source .venv/bin/activate
```

## Установка зависимостей

```bash
pip install -r requirements.txt
```

## Настройка токена

Создай файл `.env` в корне проекта:

```env
BOT_TOKEN=your_token_from_BotFather
```

Файл `.env` не должен попадать в GitHub.

## Запуск

```bash
python -m bot.main
```

## Проверка

В Telegram отправь боту:

```text
/start
/help
/ping
```

Если бот отвечает, этап 1 считается выполненным.
