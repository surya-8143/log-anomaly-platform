"""Turn free-text log messages into templates with masking + Drain (via Drain3).

Shared by the offline pipeline (``ml/``, ``logad``) and the live ``log-ingestor``
service, so both assign the same template to the same message (ADR 0025).

Two steps:
1. **Masking** replaces values we can recognise with a regex (block IDs, IPs,
   numbers) by a token such as ``<NUM>``.
2. **Drain** groups the masked messages into templates with a fixed-depth parse
   tree, replacing positions that vary between messages with ``<*>``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig


@dataclass(frozen=True)
class MaskRule:
    """Replace every match of ``pattern`` with ``<name>``."""

    name: str
    pattern: str


# Applied in order: specific patterns first, generic numbers last.
DEFAULT_MASKS: tuple[MaskRule, ...] = (
    MaskRule("BLK", r"blk_-?\d+"),  # HDFS block IDs
    MaskRule("IP", r"\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?"),  # IPv4, optional :port
    # File paths with 2+ segments (after BLK, so ".../subdir51/<BLK>" is one path).
    # Unmasked, each distinct path needs Drain to generalise it; see docs/results/hdfs-parsing.md.
    # Segments may contain "+", like the numbers NUM masks: without it, "/data/+1" became
    # "/data/<NUM>" while "/data/2" became "<PATH>" (found by a Hypothesis property test).
    MaskRule("PATH", r"(?<![\w/<>])(?:/[\w.\-+$<>]+){2,}/?"),
    # A number that is a whole token or part of punctuation, not part of a word
    # ("size 67108864" yes, "job_200811092030" no: Drain generalises those).
    MaskRule("NUM", r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?![A-Za-z0-9_])"),
)


@dataclass(frozen=True)
class DrainSettings:
    """Drain hyperparameters, tuned on HDFS_v1 (docs/results/hdfs-parsing.md).

    With every variable part masked, a high similarity threshold keeps messages
    that differ in a real word apart: at the common 0.5, "... terminating"
    (normal) and "... Interrupted." (always anomalous) became one template.
    """

    sim_th: float = 0.9  # similarity a message needs to join an existing template
    depth: int = 4  # parse-tree depth: routes on up to depth - 2 leading tokens, never the last
    max_children: int = 100  # max children per tree node before falling back to <*>


@dataclass(frozen=True)
class Template:
    template_id: int
    template: str
    occurrences: int


class TemplateParser:
    """Online template mining: one pass, no retraining, new templates appear as needed."""

    def __init__(
        self,
        settings: DrainSettings | None = None,
        masks: Sequence[MaskRule] = DEFAULT_MASKS,
        persistence: Any = None,  # a drain3 PersistenceHandler, used by the live ingestor
    ) -> None:
        settings = settings or DrainSettings()
        config = TemplateMinerConfig()
        config.drain_sim_th = settings.sim_th
        config.drain_depth = settings.depth
        config.drain_max_children = settings.max_children
        config.masking_instructions = [MaskingInstruction(m.pattern, m.name) for m in masks]
        config.mask_prefix, config.mask_suffix = "<", ">"
        # Always pass a config: without one, drain3 looks for a drain3.ini in the cwd.
        self._miner = TemplateMiner(persistence_handler=persistence, config=config)

    def add(self, content: str) -> int:
        """Learn from one message and return its template ID."""
        return int(self._miner.add_log_message(content)["cluster_id"])

    def match(self, content: str) -> int | None:
        """Template ID of the best existing match, without learning. None if no match."""
        cluster = self._miner.match(content)
        return None if cluster is None else int(cluster.cluster_id)

    def mask(self, content: str) -> str:
        """The message after masking only (useful for debugging and tests)."""
        return str(self._miner.masker.mask(content))

    def templates(self) -> list[Template]:
        """Every template learnt so far, in template-ID order."""
        clusters = sorted(self._miner.drain.clusters, key=lambda c: c.cluster_id)
        return [Template(int(c.cluster_id), str(c.get_template()), int(c.size)) for c in clusters]
