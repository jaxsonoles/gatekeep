An app is a small web tool that gatekeep builds, checks and runs for you on this server, reached from your devices over the tailnet. You write one sentence. You press two buttons. You paste any key the app needs.

### Making one

Press **New** in the top bar and keep **App** selected. Give it a name and say what it should do in a sentence or two, such as "current conditions and a 5-day forecast for a city I pick, from OpenWeatherMap". Name the service it uses, if it uses one. Press **Create app**.

gatekeep then does the setup you would otherwise do by hand:

- makes a repository from its web app template, a small Python server with a plain HTML page and nothing to install
- saves the start command `python3 -m app` and the check `python3 -m unittest -q`
- turns on **Auto-approve safe commands** for the repository, so a build does not wait for you to allow reading files or running its tests
- makes four agents the first time, **App planner** on the Spec role, **App builder** on the App role, **App builder (large)** on the Implement (large) role and **App checker** on the Endpoint checker role, and names them as this board's Plan, Build, large-build and endpoints agents, with no reviewer
- files your sentence as an issue and sends its card to **Plan**

You land on the repository's **App** tab.

### What happens next

**Plan** reads the template and posts a short plan on the issue. For the first issue it plans the basic version: the smallest page that shows your idea working, with the rest left for later issues. The plan ends with **Needs**, the keys the app will read, and **Size**, which decides who builds it: a large plan goes to **App builder (large)**, everything else to **App builder**. Unless the plan has open questions, **Build** starts on its own. The builder writes the app and its tests, and gatekeep runs the check. The check is the unit tests and then a boot test of gatekeep's own: it starts the app with no keys set and requires its page to load. An app that crashes without its key fails.

A passing build opens a pull request and waits. The **App** tab says where things are while this runs, and links the card, the run and the pull. A plan with open questions, or a build that fails, waits on the card for you, the same as any other card.

A typical app takes two runs, on the order of $1 to $3 and ten minutes.

### Keys

**Keys** lists every key the app asks for, from the plan and from the code's own list (`config.NEEDS` in `app/config.py`). Paste the value and press **Save**. The value is never shown again; the page only says **set**. **Replace** and **Remove** do what they say, and **Add another key by name** takes one the app did not list.

A key reaches two things: the deployed app, and a **Try it** that you start yourself. It never reaches an agent run, a setup command, the check, anyone else's preview, or your phone. The check runs with no keys at all, which is why an app must start without them. Saving a key on a deployed app restarts it so the app sees the new value.

Names gatekeep sets itself, such as `PORT`, `HOST`, `APP_DATA_DIR` and anything starting `GATEKEEP_` or `ANTHROPIC_`, cannot be keys.

### Try it

The **Quick start** button under **Try it** runs the build waiting in the pull request, or main when nothing is waiting, as a preview only you can open, with your keys. It is the same button as on the **Preview** tab.

### Deploy

**Deploy** asks for your PIN, merges the waiting pull request into main, and turns on **Deploy to tailnet**, all in one step. With a build waiting the button reads **Merge #n and deploy**, or **Merge #n and redeploy** once the app is already live. The address appears once the app answers.

The button is disabled, with the reason under it, when deployments are off on the server, when the waiting pull request's check did not pass, or when the tailnet is not ready. Close a pull request you do not want and **Deploy** puts out what is on main.

### State that lasts

Every deploy replaces the app's files. What the app must keep, such as saved cities or a cache, goes in the folder named by `APP_DATA_DIR`, which gatekeep keeps across every redeploy and never deletes. The template's `config.DATA_DIR` already points there. A **Try it** does not get that folder, so trying a branch never touches the deployed app's data.

### Changing an app

File an issue on the repository, or put a card on its board, and send it to **Plan**. The same planner and builder take it from there, and **Deploy** lands the result.

### A repository is an app too

**Repository** on the New page starts from the same template, with the same start command and check, and is deployed to your tailnet as it is made. What it does not do is name agents or file an issue: you plan it with **Plan it with an agent first**, or file its issues yourself, and pick its agents under **Pipeline**. Untick **Start from the web dashboard template** for a bare repository with a README and nothing set.
