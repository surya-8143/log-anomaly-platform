# Performance

Measured by `task perf` (`deploy/tests/test_perf.py`, [ADR 0074](../adr/0074-load-tests.md)) on 2026-12-23, on Windows 11 with 10 CPUs and 7.8 GB for Docker, and 0 other containers running. The numbers describe this machine, not the code alone.

## Ingestion capacity

k6 sent the recorded busy minute's traces (ADR 0044) into `logs.raw` through Redpanda's HTTP Proxy, as the Collector writes them, about 150 lines a request, at each rate for 120 s. Each consumer's lag was read every 5 s over the step's last 100 s and fitted with a line. A consumer keeps up while its lag grows by no more than 5% of the lines it is offered. The detector is offered what log-ingestor passed on. Busy normal traffic is about 10 lines a second.

- **log-ingestor** kept up to **2,000** lines a second; the most it read in a step was 2,013 lines a second. After the last step it caught up in 152 s.
- **The detector** kept up to **125** lines a second; the most it read in a step was 149 lines a second. After the last step it had not caught up within 10 minutes (853,420 lines left).

Lines a second, and each consumer's lag growth in lines a second:

| Asked | Redpanda took | Send p95 | log-ingestor read | Its lag grew | Keeps up | Detector read | Its lag grew | Keeps up |
| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| 125 | 127 | 105 ms | 126 | 0 | yes | 128 | -1 | yes |
| 250 | 252 | 106 ms | 260 | 1 | yes | 149 | 103 | **no** |
| 500 | 502 | 106 ms | 519 | -0 | yes | 89 | 415 | **no** |
| 1,000 | 1,003 | 106 ms | 1,016 | 1 | yes | 80 | 948 | **no** |
| 2,000 | 2,002 | 106 ms | 2,013 | 35 | yes | 52 | 1,808 | **no** |
| 4,000 | 4,000 | 108 ms | 1,709 | 2,427 | **no** | 42 | 1,459 | **no** |

Requests Redpanda refused: 0. Requests k6 could not start in time: 2.

CPU, in % of one core (averaged over each step's last 100 s; `docker stats` every 15 s), and the most memory each used:

| Asked | redpanda | log-ingestor | detector | platform-db | correlator | k6 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 125 | 3 % (164 MB) | 3 % (62 MB) | 45 % (77 MB) | 0 % (59 MB) | 8 % (54 MB) | 3 % (31 MB) |
| 250 | 4 % (178 MB) | 12 % (65 MB) | 93 % (94 MB) | 4 % (79 MB) | 6 % (54 MB) | 5 % (31 MB) |
| 500 | 2 % (209 MB) | 24 % (74 MB) | 99 % (136 MB) | 6 % (123 MB) | 6 % (66 MB) | 9 % (32 MB) |
| 1,000 | 9 % (268 MB) | 40 % (91 MB) | 105 % (172 MB) | 5 % (195 MB) | 0 % (54 MB) | 17 % (32 MB) |
| 2,000 | 9 % (395 MB) | 83 % (114 MB) | 104 % (222 MB) | 30 % (236 MB) | 0 % (55 MB) | 40 % (34 MB) |
| 4,000 | 9 % (581 MB) | 96 % (198 MB) | 107 % (224 MB) | 19 % (232 MB) | 12 % (60 MB) | 51 % (43 MB) |
