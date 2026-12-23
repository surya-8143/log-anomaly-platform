# Performance

Measured by `task perf` (`deploy/tests/test_perf.py`, [ADR 0074](../adr/0074-load-tests.md), [ADR 0076](../adr/0076-api-latency-test.md)) on 2026-12-23, on Windows 11 with 10 CPUs and 7.8 GB for Docker, and 0 other containers running. The numbers describe this machine, not the code alone.

## Ingestion capacity

k6 sent the recorded busy minute's traces (ADR 0044) into `logs.raw` through Redpanda's HTTP Proxy, as the Collector writes them, about 150 lines a request, at each rate for 120 s. Each consumer's lag was read every 5 s over the step's last 100 s and fitted with a line. A consumer keeps up while its lag grows by no more than 5% of the lines it is offered. The detector is offered what log-ingestor passed on. Busy normal traffic is about 10 lines a second.

- **log-ingestor** kept up to **2,000** lines a second; the most it read in a step was 3,101 lines a second. After the last step it caught up in 50 s.
- **The detector** kept up to **4,000** lines a second; the most it read in a step was 3,101 lines a second. After the last step it caught up in 55 s.

Lines a second, and each consumer's lag growth in lines a second:

| Asked | Redpanda took | Send p95 | log-ingestor read | Its lag grew | Keeps up | Detector read | Its lag grew | Keeps up |
| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| 125 | 127 | 106 ms | 127 | 0 | yes | 129 | 1 | yes |
| 250 | 251 | 105 ms | 255 | -0 | yes | 255 | 1 | yes |
| 500 | 502 | 105 ms | 515 | 1 | yes | 511 | 0 | yes |
| 1,000 | 1,003 | 105 ms | 1,026 | -0 | yes | 1,026 | -2 | yes |
| 2,000 | 2,000 | 105 ms | 2,021 | 1 | yes | 2,021 | 2 | yes |
| 4,000 | 4,003 | 105 ms | 3,101 | 926 | **no** | 3,101 | 4 | yes |

Requests Redpanda refused: 0. Requests k6 could not start in time: 0.

CPU, in % of one core (averaged over each step's last 100 s; `docker stats` every 15 s), and the most memory each used:

| Asked | redpanda | log-ingestor | detector | platform-db | correlator | k6 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 125 | 4 % (164 MB) | 5 % (62 MB) | 1 % (77 MB) | 2 % (59 MB) | 0 % (53 MB) | 3 % (31 MB) |
| 250 | 3 % (180 MB) | 5 % (62 MB) | 1 % (84 MB) | 1 % (80 MB) | 0 % (54 MB) | 4 % (31 MB) |
| 500 | 2 % (209 MB) | 10 % (75 MB) | 2 % (102 MB) | 3 % (121 MB) | 0 % (54 MB) | 6 % (32 MB) |
| 1,000 | 3 % (268 MB) | 38 % (91 MB) | 15 % (129 MB) | 7 % (192 MB) | 11 % (54 MB) | 13 % (34 MB) |
| 2,000 | 5 % (387 MB) | 67 % (106 MB) | 7 % (187 MB) | 9 % (232 MB) | 0 % (54 MB) | 22 % (38 MB) |
| 4,000 | 6 % (580 MB) | 77 % (154 MB) | 22 % (256 MB) | 23 % (224 MB) | 8 % (54 MB) | 35 % (39 MB) |

## API latency

After the ingestion test, platform-db held 946,336 log lines, 10 scored minutes, 30 anomalies and 1 incident. k6 signed in once as the demo viewer and asked the dashboard's reads in turn (12 routes, each with the API's defaults and the same share of the requests), at each rate for 60 s. It started each request on time, whether or not earlier ones had been answered, as many dashboards would. A rate is fast enough while every route's p95 is at most 300 ms and no request failed or was dropped.

- **platform-api** was fast enough up to **50** requests a second. At 10 a second, its slowest route was `logs_rare_word`, with a p95 of 98 ms.
- k6 could start at most 86 requests a second (asked for 100). Past that, all its 200 open requests were waiting for answers, and it dropped the rest.

Each route's p95 in ms, by rate (requests a second, all routes together); over 300 ms in bold:

| Route | 10 | 25 | 50 | 100 | 200 | 400 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `health` | 17 | 12 | 14 | **2,639** | **3,114** | **3,266** |
| `scores` | 13 | 13 | 13 | **2,598** | **3,002** | **3,221** |
| `logs` | 16 | 17 | 17 | **2,558** | **3,022** | **3,242** |
| `logs_rare_word` | 98 | 89 | 104 | **2,670** | **3,089** | **3,279** |
| `logs_common_word` | 25 | 22 | 24 | **2,591** | **2,985** | **3,221** |
| `logs_of_a_trace` | 11 | 12 | 15 | **2,572** | **2,999** | **3,246** |
| `templates` | 15 | 13 | 19 | **2,643** | **3,020** | **3,181** |
| `anomalies` | 11 | 10 | 17 | **2,555** | **2,947** | **3,220** |
| `incidents` | 10 | 9 | 12 | **2,604** | **3,049** | **3,214** |
| `incident` | 34 | 26 | 37 | **2,750** | **3,174** | **3,318** |
| `drift` | 17 | 14 | 23 | **2,629** | **3,035** | **3,216** |
| `model_events` | 12 | 9 | 11 | **2,583** | **3,027** | **3,227** |
| All | 50 | 54 | 57 | **2,626** | **3,050** | **3,246** |
| Started a second | 10 | 25 | 50 | 86 | 83 | 77 |
| Failed | 0 | 0 | 0 | 0 | 0 | 0 |
| Dropped | 0 | 0 | 0 | 832 | 7,031 | 19,397 |
| Fast enough | yes | yes | yes | **no** | **no** | **no** |

CPU, in % of one core (averaged over each step but its first 10 s), and the most memory each used:

| Asked | platform-api | platform-db | k6 |
| ---: | ---: | ---: | ---: |
| 10 | 16 % (75 MB) | 14 % (224 MB) | 3 % (29 MB) |
| 25 | 23 % (76 MB) | 27 % (225 MB) | 5 % (33 MB) |
| 50 | 37 % (77 MB) | 53 % (233 MB) | 7 % (34 MB) |
| 100 | 129 % (103 MB) | 140 % (239 MB) | 15 % (134 MB) |
| 200 | 128 % (107 MB) | 130 % (243 MB) | 18 % (182 MB) |
| 400 | 142 % (131 MB) | 139 % (235 MB) | 23 % (186 MB) |
