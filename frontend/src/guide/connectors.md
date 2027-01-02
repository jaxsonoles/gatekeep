A connector is a credential you lend gatekeep so it can read something outside itself on your behalf: your mailbox, a web API, one of your repositories. **Connectors** on your account page lists yours, with **Add a connector** underneath.

Nothing reads a connector on its own. It sits in the list until an automation names it, and until then adding one changes nothing but the list. What an automation can do with one is the subject of the Automations section.

### The kinds

| Kind | What it reads | What it needs |
|---|---|---|
| **Mail** | A mailbox over IMAP: a search for messages and the text of one message. Read-only. Nothing gatekeep does marks a message read, moves it, deletes it or sends anything. | The IMAP host and the mailbox address, and either an app password or a Microsoft sign-in. |
| **HTTP** | One URL you saved, fetched with GET, with a path or query added when a step asks for one. The host never changes. | The URL, and if the service wants a token, the header name and its value. |
| **Repository** | One of your own repositories: recent commits, issues, pull requests, or a file at a ref. | Nothing but which one. |

A URL cannot point at this machine or at a private network, and a page that redirects there is refused too. That includes gatekeep itself.

### Secrets

An app password or a header value goes in once. gatekeep seals it on the server and never shows it again; the list says only that one is set. To change it, edit the connector and type a new one; leaving the box empty keeps the old one, unless you also change the host it is sent to. Then the saved one is removed, the row says so, and you type it again. Deleting the connector deletes the secret with it.

An agent token cannot list, read, add or change a connector. The page is signed-in people only.

### Testing one

**Test** makes the smallest real call with the saved credential and reports one sentence: signed in, how many messages, what the URL answered, how many commits. When it fails, the reason stays on the row until the next test or edit. The data itself is never shown here.

### A personal Outlook mailbox

Outlook.com, Hotmail and Live accounts have no app passwords, so a Mail connector for one picks **A Microsoft sign-in** and needs the client id of an Azure app registration (a public client with the device-code flow allowed and the IMAP permission). Save the connector, then press **Sign in with Microsoft**: the row shows a code and a link. Open the link on any device, enter the code, sign in, and the row updates by itself. The code works for about fifteen minutes; **Sign in with Microsoft** starts a fresh one.

From then on gatekeep signs in silently. If Microsoft ends the sign-in, Test says so and the button comes back.

### What never happens with one

- The credential is never handed to an agent run, an app, a check, a preview or your phone. gatekeep makes the call itself and passes on the answer as data.
- A search of your mail is built from a fixed set of words (`UNSEEN`, `FROM`, `SUBJECT`, `SINCE` and a few more); nothing else reaches the mailbox.
- What comes back is capped in size, and anything a mailbox or a page says is treated as text, never as an instruction.
