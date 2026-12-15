# log-templates

Turns log messages into templates: regex masking, then Drain (via Drain3). One small package, so the ML pipeline (`ml/`, `logad`) and the live `log-ingestor` give the same message the same template, and the ingestor does not install the ML stack (ADR 0025).

```python
from log_templates import TemplateParser

parser = TemplateParser()
parser.add("Deleting block blk_42 file")  # learns, returns the template ID
parser.templates()  # [Template(template_id=1, template="Deleting block <BLK> file", occurrences=1)]
```

The masks and Drain settings were tuned on HDFS_v1 (ADR 0003, `docs/results/hdfs-parsing.md`).
