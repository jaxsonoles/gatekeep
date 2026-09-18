gatekeep is built for more than one person on a server, and **Community** in the top bar is what the others chose to share: the repositories they built, the roles they worked out, the agents they wired up, and the setups they run them with. Everyone here has an account, so you always know who made each one.

### Internal, private, and published

A repository that is not private is internal: every account on this gatekeep can read it, clone it, and file issues on it. "I tried it and it broke" is the point of sharing it. Writing to it, putting work on its board, opening a pull request and starting a preview stay the owner's. Nobody without an account can read anything, over the API or over git.

A private repository is readable by you and your tokens and nobody else. To anyone else it does not exist; there is no "forbidden" page that would give it away.

Readable is not the same as recommended. Publishing is a separate step on the repository's Settings tab, **Publish to Community Tools**, with up to eight topics to file it under. That puts it in the catalog for everyone else and shows them a **Quick start** button. A private repository cannot be published, and making a published one private delists it. Publishing is human-only because it is the step that lets another account run your start command.

### The five tabs

**Repositories** lists published repositories with their topics, stars and open counts. Open one to read it or to quick-start it in a sandbox.

**Roles** lists shared roles. **Copy to my roles** puts a copy in your library. It arrives able to commit nothing, pre-approving nothing and with subagents off, whatever the original says, and the author's later edits do not reach your copy.

**Agents** lists shared agent recipes. **Copy to my agents** copies the provider, model and role into your account, and only those overrides that cannot widen what the role allows. No token comes with it, and its role comes only if the owner shared that too; otherwise the copy arrives with no role rather than a borrowed one.

**Setups** lists shared pipelines: a repository's board columns, the role behind each stage with its instructions, the notes for agents and the monthly budget. **Read it** opens the roles and notes. Pick one of your repositories under **onto…** and press **Copy setup**: the columns are copied onto its board, which must have no cards yet; each stage gets a fresh agent of yours on a closed copy of the role, committing nothing and pre-approving nothing until you widen it; the notes and budget come across. The setup, verify and start commands never do. A command is shell you would run on your own machine, so you set those yourself. To share yours, tick **Publish the pipeline as a Setup** on the repository's Settings tab; a private repository's setup cannot be published, and going private delists it.

**Automations** lists shared automations: their name, prompt, shape, trigger and topics, never the owner's repository, the agent it runs as, what it may reach, whether it is on, or when it last ran. **Copy to my automations** puts a copy in your library, switched off, with no agent and no repository, carrying its prompt and trigger across. It cannot fire until you pick your own and turn it on. See the Automations section for what a trigger is.

Your own published things are never listed back to you. They are already in your library, so from your side the catalog looks unchanged after you publish.

### What to trust

Shared means readable, not vetted. A start command runs on this machine, and a role's instructions are what your agent will be told to do. Read both before you use them. Your own repositories run unsandboxed; a visitor's Quick start on your tool, and yours on theirs, runs in the sandbox described under Quick start and previews.
