# Setting up

About five minutes on a Mac. Do it yourself, or let your coding agent do it.

## Let your agent do it

Paste this into Claude Code, Codex, OpenCode, OMP or any other agent that can run commands:

> Set up Pensieve for me from https://github.com/forhumanin/forhuman-pensieve. Follow docs/setup.md, and ask me before you change my settings.

## Steps

1. **Get the code.** Put it somewhere it can stay, because it runs from there.

   ```bash
   git clone https://github.com/forhumanin/forhuman-pensieve.git
   cd forhuman-pensieve/pensieve
   ```

2. **See which agents are here.** This changes nothing.

   ```bash
   python3 setup.py
   ```

3. **Connect them.** New sessions then ask which Linear project they are for. Your other settings stay, and a copy of each changed file is kept.

   ```bash
   python3 setup.py on
   ```

4. **Linear.** Make a read-only key in Linear's settings, under Security & access. Then run this and paste the key. It goes into the macOS Keychain.

   ```bash
   python3 linear.py key
   ```

5. **Garmin,** only if you have a watch and a key.

   ```bash
   python3 garmin.py key
   ```

6. **Keep it running,** now and after every login.

   ```bash
   python3 tracker.py login-on
   ```

7. **Open http://127.0.0.1:4777.** Your existing logs are already counted. Start a new session with your agent, and it should ask for a project.

Without Linear you still get tokens and hours, but not per project.

## Undo

```bash
python3 tracker.py login-off
python3 setup.py off
```

Your data stays in `~/Library/Application Support/Pensieve/` until you delete it.

## If you are the agent doing this

- Run step 2 first and tell the person what you found. Ask before steps 3 and 6, because they change settings.
- **Never ask for a key in the chat, and never read, print or store one.** Ask the person to run steps 4 and 5 in their own terminal, and wait.
- If `setup.py` says that a settings file could not be understood, don't repair it yourself. Show the person the message.
- Don't open the databases or logs to check your work. `curl -s http://127.0.0.1:4777/api/health` says whether everything is read.
- If the person's agent isn't in the list, see "Adding an agent" in [architecture.md](architecture.md). It is one file.
