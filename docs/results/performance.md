# Performance

Measured by `task perf` (`deploy/tests/test_perf.py`, [ADR 0074](../adr/0074-load-tests.md)) on 2026-12-23, on Windows 11 with 10 CPUs and 7.8 GB for Docker, and 0 other containers running. The numbers describe this machine, not the code alone.

## Ingestion capacity

k6 sent the recorded busy minute's traces (ADR 0044) into `logs.raw` through Redpanda's HTTP Proxy, as the Collector writes them, about 150 lines a request, at each rate for 120 s. Each consumer's lag was read every 5 s over the step's last 100 s and fitted with a line. A consumer keeps up while its lag grows by no more than 5% of the lines it is offered. The detector is offered what log-ingestor passed on. Busy normal traffic is about 10 lines a second.

- **log-ingestor** kept up to **2,000** lines a second; the most it read in a step was 3,143 lines a second. After the last step it caught up in 45 s.
- **The detector** kept up to **4,000** lines a second; the most it read in a step was 3,165 lines a second. After the last step it caught up in 50 s.

Lines a second, and each consumer's lag growth in lines a second:

| Asked | Redpanda took | Send p95 | log-ingestor read | Its lag grew | Keeps up | Detector read | Its lag grew | Keeps up |
| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| 125 | 125 | 104 ms | 127 | 1 | yes | 127 | -0 | yes |
| 250 | 252 | 105 ms | 258 | 0 | yes | 260 | 1 | yes |
| 500 | 502 | 104 ms | 502 | 0 | yes | 506 | 3 | yes |
| 1,000 | 1,002 | 104 ms | 1,013 | 1 | yes | 1,017 | 3 | yes |
| 2,000 | 2,000 | 104 ms | 2,020 | 4 | yes | 2,028 | -8 | yes |
| 4,000 | 4,003 | 104 ms | 3,143 | 885 | **no** | 3,165 | -11 | yes |

Requests Redpanda refused: 0. Requests k6 could not start in time: 0.

CPU, in % of one core (averaged over each step's last 100 s; `docker stats` every 15 s), and the most memory each used:

| Asked | redpanda | log-ingestor | detector | platform-db | correlator | k6 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 125 | 2 % (213 MB) | 2 % (62 MB) | 0 % (77 MB) | 1 % (81 MB) | 0 % (54 MB) | 1 % (29 MB) |
| 250 | 2 % (230 MB) | 10 % (65 MB) | 5 % (85 MB) | 1 % (102 MB) | 5 % (54 MB) | 3 % (33 MB) |
| 500 | 2 % (260 MB) | 13 % (73 MB) | 1 % (101 MB) | 2 % (135 MB) | 0 % (54 MB) | 5 % (31 MB) |
| 1,000 | 3 % (319 MB) | 27 % (81 MB) | 3 % (129 MB) | 4 % (208 MB) | 0 % (54 MB) | 9 % (33 MB) |
| 2,000 | 7 % (435 MB) | 69 % (103 MB) | 5 % (186 MB) | 15 % (228 MB) | 0 % (54 MB) | 22 % (38 MB) |
| 4,000 | 8 % (632 MB) | 84 % (155 MB) | 14 % (252 MB) | 17 % (229 MB) | 4 % (54 MB) | 33 % (39 MB) |
