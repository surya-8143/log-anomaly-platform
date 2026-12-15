"""Templates for log messages: the shared parser (libs/log-templates), with its state kept
where the ingestor can store it in the same transaction as the events.

Drain3 hands its whole state over (`save_state`) whenever a template is created or
changes, and every few minutes. Here that state is only held in memory; the ingestor
writes it to Postgres together with the batch that changed it. After a crash, the
parser starts again from the state of the last stored batch, and that batch's lines,
read again, get the same template IDs.
"""

import logging

from log_templates import TemplateParser

# drain3 logs "Starting Drain3 template miner" and its saves at INFO, with values in
# the text (ADR 0014): turned down to warnings.
logging.getLogger("drain3").setLevel(logging.WARNING)


class StateStash:
    """A drain3 persistence handler that keeps the state for the ingestor to store."""

    def __init__(self, stored: bytes | None) -> None:
        self._stored = stored
        self._pending: bytes | None = None

    def load_state(self) -> bytes | None:  # called by drain3 once, at start
        return self._stored

    def save_state(self, state: bytes) -> None:  # called by drain3
        self._pending = state

    def take(self) -> bytes | None:
        """The state to store, if it changed since the last call; else None."""
        state, self._pending = self._pending, None
        return state


class Templates:
    """Finds each message's template and remembers which templates are new."""

    def __init__(self, stored_state: bytes | None = None) -> None:
        self._stash = StateStash(stored_state)
        self._parser = TemplateParser(persistence=self._stash)
        self._known = {template.template_id for template in self._parser.templates()}

    def parse(self, message: str) -> int:
        """Learn from one message and return its template ID."""
        return self._parser.add(message)

    def texts(self) -> dict[int, str]:
        """Every template's current text, by ID. A template's text can still change as
        Drain3 sees more messages (a word that varies becomes <*>); its ID does not."""
        return {template.template_id: template.template for template in self._parser.templates()}

    def new_ids(self) -> list[int]:
        """Template IDs created since the last call."""
        now = set(self.texts())
        new, self._known = sorted(now - self._known), now
        return new

    def take_state(self) -> bytes | None:
        """The parser's state to store with this batch, if it changed; else None."""
        return self._stash.take()
