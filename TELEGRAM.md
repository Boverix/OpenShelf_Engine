# Telegram bot

Search your catalog and check jobs from your phone. It is read only, sends no
documents, and answers only the chats you list. It needs no open port.

Your searches and the answers pass through Telegram's servers, unlike the CLI and
web interface.

## Set up (service installation)

1. In Telegram, message `@BotFather`, send `/newbot` and copy the token.
2. Save the token, readable only by the service:

```bash
sudo install -m 600 -o openshelf -g openshelf /dev/null /var/lib/openshelf/data/telegram.token
```

```bash
sudo nano /var/lib/openshelf/data/telegram.token
```

3. Start the bot:

```bash
sudo systemctl enable --now openshelf-telegram
```

4. Send your bot any message. It stays silent and logs your chat number:

```bash
sudo grep "ignored a message" /var/lib/openshelf/logs/openshelf.log
```

5. Set `telegram.allowed_chats` in `/var/lib/openshelf/config.yaml`, for example
   `allowed_chats: "123456789"`, then:

```bash
sudo systemctl restart openshelf-telegram
```

If `config.yaml` has no `telegram:` section, add it. Allowing a group's number
lets every member of that group search.

## Commands

Send words to search. `/author`, `/title`, `/isbn`, `/doi`, `/more`,
`/show ID`, `/status`, `/jobs`, `/help`.

Addresses found inside catalog text are replaced with `[address removed]`; the
only links sent are those from "where to find it". Names that merely look like
addresses, such as `Node.js`, are replaced too.
