**Server agent** in the top bar reads out the Claude Code your runs spend: which subscription it is on and how much of it is used, what it is connected to, and what your sessions have burned. It is read as your server account, so what you see is yours. Nothing on the page changes anything; installing and signing in stay under **Your account**.

### What is on it

- **Tiles** at the top: the subscription plan, who is signed in, the Claude Code version, and the default model.
- **Usage**: the plan's rolling windows, the five-hour session and the weekly ones, each as a meter with the percentage used and when it resets. This is the same information the CLI shows, fetched on the server with that account's own credentials, and only the percentages and reset times come back to the page.
- **Sessions**: what your Claude Code sessions on this server have used in the last stretch of days, by tokens, by day and by project, with the recent sessions listed. It is read from the account's own transcripts.
- **Spent through gatekeep**: your agents' runs and conversations as the CLI reported them, with counts, run cost, tokens in and out, and chat cost. This is the number to compare against Usage when you want to know how much of the plan gatekeep itself is consuming.
- **Connectors**: the MCP servers configured for the account and whether each is connected.
- **Plugins** and **Tools and rules**: installed plugins, and the skills, subagents, commands, hooks and permission rules in the account's Claude Code settings.
- **Global settings**: model, theme, config directory, known projects and the like. Environment variables show by name only, never by value.

**Refresh** re-reads all of it. The "as of" time says when it was last read.

### What it will not show you

No token, no account or organisation id, and no setting value that could be a secret. The page shows what `claude` itself would print for status, and no more.

### Why the runs never see any of this

A run starts with none of the connectors, plugins or skills listed here. Every run is started with a strict, empty MCP configuration and project-only settings, so an issue cannot steer an agent into your calendar or your mail, and a long run's token bill stays with the task. This page tells you what your account has; the runs deliberately do not get it.
