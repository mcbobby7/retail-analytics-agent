"""Preferences and feedback in the chat.

- ``/prefs`` shows what the agent has learned about how you like answers,
  ``/prefs reset`` puts everything back to the defaults.
- ``/good`` and ``/bad`` rate the last answer, optionally with a reason
  ("/bad too long"). A reason that says something about style is applied
  straight away. A /good answer is also saved as a draft trio for the
  analysts to review.
- Saying "from now on, use bullet points" or "remember that I care about
  margin" anywhere in the chat updates your preferences without an LLM call.
"""

from dataclasses import dataclass

from retail_agent.application.agent.graph import AgentReply
from retail_agent.application.knowledge.drafts import DraftTrios
from retail_agent.application.personalization.cues import (
    parse_standing_request,
    trailing_question,
)
from retail_agent.application.personalization.service import Preferences, Rating
from retail_agent.application.ports import PersonaSource
from retail_agent.domain.personalization import Persona, UserPreferences
from retail_agent.interfaces.cli.chat import ChatLoop


def describe(preferences: UserPreferences) -> str:
    lines = [
        f"  Format    {preferences.answer_format.value}",
        f"  Depth     {preferences.depth.value}",
        f"  Charts    {preferences.visuals.value}",
    ]
    if preferences.notes:
        lines.append("  Notes")
        lines.extend(f"    - {note}" for note in preferences.notes)
    return "\n".join(lines)


def describe_persona(persona: Persona) -> str:
    edited = ""
    if persona.updated_by or persona.updated_at:
        when = persona.updated_at.date().isoformat() if persona.updated_at else ""
        edited = f", edited by {persona.updated_by or 'someone'}" + (f" on {when}" if when else "")
    return (
        f"  {persona.name} (version {persona.version}{edited})\n"
        f"  Tone: {persona.tone}\n"
        f"  {persona.instructions}"
    )


@dataclass
class PreferenceCommands:
    loop: ChatLoop
    preferences: Preferences
    drafts: DraftTrios | None = None
    persona: PersonaSource | None = None

    def install(self) -> None:
        if self.persona is not None:
            self.loop.add_command(
                "/persona", "the house style answers are written in", self.show_persona
            )
        self.loop.add_command("/prefs", "how you like answers: /prefs [reset]", self.show)
        self.loop.add_command("/good", "that answer was good: /good [why]", self.good)
        self.loop.add_command("/bad", "that answer missed: /bad [why]", self.bad)
        self.loop.interceptors.append(self.intercept)

    def show(self, argument: str) -> None:
        if argument.strip().lower() == "reset":
            self.preferences.reset(self.loop.session.user.id)
            self.loop.console.print("[dim]Done, back to the defaults.[/]")
            return
        current = self.preferences.for_user(self.loop.session.user.id)
        self.loop.console.print(describe(current))
        self.loop.console.print(
            '[dim]Change these by just saying so, e.g. "from now on use tables" or '
            '"remember that I care about margin".[/]'
        )

    def show_persona(self, _: str) -> None:
        assert self.persona is not None
        self.loop.console.print(describe_persona(self.persona.current()))
        problem = getattr(self.persona, "last_error", "")
        if problem:
            self.loop.console.print(
                f"[yellow]The persona file has a problem, so this is the last version that "
                f"worked: {problem}[/]"
            )

    def good(self, comment: str) -> None:
        self._rate(Rating.GOOD, comment)

    def bad(self, comment: str) -> None:
        self._rate(Rating.BAD, comment)

    def _rate(self, rating: Rating, comment: str) -> None:
        reply = self.loop.last_reply
        if reply is None:
            self.loop.console.print("[dim]Nothing to rate yet. Ask a question first.[/]")
            return
        user_id = self.loop.session.user.id
        before = self.preferences.for_user(user_id)
        after = self.preferences.feedback(user_id, reply.trace_id, rating, comment)
        thanks = "Thanks, glad that helped." if rating is Rating.GOOD else "Thanks for saying."
        if self._put_forward(rating, reply):
            thanks += " I've also put it forward as an example for the analysts to review."
        if after != before:
            thanks += " I'll keep that in mind for next time."
        elif rating is Rating.BAD and not comment:
            thanks += (
                " If you tell me what was off (/bad too long, /bad wanted a table) I can adjust."
            )
        self.loop.console.print(f"[dim]{thanks}[/]")

    def _put_forward(self, rating: Rating, reply: AgentReply) -> bool:
        """Save a /good answer as a draft trio. True if one was saved."""
        if rating is not Rating.GOOD or self.drafts is None:
            return False
        return self.drafts.from_reply(self.loop.last_question, reply) is not None

    def intercept(self, line: str) -> bool:
        request = parse_standing_request(line)
        if request is None:
            return False
        self.preferences.apply(self.loop.session.user.id, request)
        if request.note:
            self.loop.console.print(f"[dim]Noted. I'll remember: {request.note}[/]")
            return True
        changes = ", ".join(request.cues.describe())
        self.loop.console.print(f"[dim]Got it, {changes} from now on. (/prefs to see them all)[/]")
        question = trailing_question(line)
        if question:
            self.loop.ask(question)
        return True
