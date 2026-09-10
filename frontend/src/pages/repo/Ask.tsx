import { ConversationView } from '../../components/Conversation'

/** Openers that show what the supervisor is actually for: it can see the board
 *  and every run's verdict, so the useful questions are about state, not code. */
const SUGGESTIONS = [
  'What is this project, and what state is it in?',
  'What is not working right now?',
  'What should I pick up next, and why that?',
  'Where do the docs disagree with the code?',
]

export function AskPage() {
  return (
    <ConversationView
      kind="ask"
      heading="Ask"
      emptyTitle="Ask about this project"
      emptyHint="It reads the docs and the code, and it knows what the board holds and which runs passed. Ask it for status, for an honest opinion, or for what to do next."
      sideBlurb="Nothing asked yet. The supervisor reads this repo's docs, its board and every run's verdict, and answers on the side — it changes nothing."
      suggestions={SUGGESTIONS}
      placeholder="Ask about this project…"
    />
  )
}
