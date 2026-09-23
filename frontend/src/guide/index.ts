// The Guide's table of contents. One markdown file per section, in reading
// order; the id is the anchor. Adding a feature means adding to a file here or
// adding a file and a row (CLAUDE.md, "The guide").
import start from './start.md?raw'
import apps from './apps.md?raw'
import loop from './loop.md?raw'
import board from './board.md?raw'
import agents from './agents.md?raw'
import roles from './roles.md?raw'
import runs from './runs.md?raw'
import automations from './automations.md?raw'
import connectors from './connectors.md?raw'
import askPlan from './ask-plan.md?raw'
import preview from './preview.md?raw'
import deploy from './deploy.md?raw'
import community from './community.md?raw'
import accounts from './accounts.md?raw'
import phone from './phone.md?raw'
import serverAgent from './server-agent.md?raw'
import server from './server.md?raw'
import practices from './practices.md?raw'
import limits from './limits.md?raw'
import glossary from './glossary.md?raw'

export type GuideSection = { id: string; title: string; body: string }

export const GUIDE: GuideSection[] = [
  { id: 'start', title: 'Start here', body: start },
  { id: 'apps', title: 'Apps', body: apps },
  { id: 'loop', title: 'The development loop', body: loop },
  { id: 'board', title: 'Issues and the board', body: board },
  { id: 'agents', title: 'Agents and tokens', body: agents },
  { id: 'roles', title: 'Roles', body: roles },
  { id: 'runs', title: 'Runs and the worker', body: runs },
  { id: 'automations', title: 'Automations', body: automations },
  { id: 'connectors', title: 'Connectors', body: connectors },
  { id: 'ask-plan', title: 'Ask and Plan', body: askPlan },
  { id: 'preview', title: 'Quick start and previews', body: preview },
  { id: 'deploy', title: 'Deploy to tailnet', body: deploy },
  { id: 'community', title: 'Community', body: community },
  { id: 'accounts', title: 'Accounts, sign-in and the PIN', body: accounts },
  { id: 'phone', title: 'Phone notifications', body: phone },
  { id: 'server-agent', title: 'Server agent', body: serverAgent },
  { id: 'server', title: 'Server settings', body: server },
  { id: 'practices', title: 'Getting the most out of it', body: practices },
  { id: 'limits', title: 'What never happens', body: limits },
  { id: 'glossary', title: 'Words gatekeep uses', body: glossary },
]
