# Performance

Measured by `task perf` (`deploy/tests/test_perf.py`, [ADR 0074](../adr/0074-load-tests.md), [ADR 0076](../adr/0076-api-latency-test.md)) on 2026-12-23, on Windows 11 with 10 CPUs and 7.8 GB for Docker, and 0 other containers running. The numbers describe this machine, not the code alone.

## Ingestion capacity

k6 sent the recorded busy minute's traces (ADR 0044) into `logs.raw` through Redpanda's HTTP Proxy, as the Collector writes them, about 150 lines a request, at each rate for 120 s. Each consumer's lag was read every 5 s over the step's last 100 s and fitted with a line. A consumer keeps up while its lag grows by no more than 5% of the lines it is offered. The detector is offered what log-ingestor passed on. Busy normal traffic is about 10 lines a second.

- **log-ingestor** kept up to **2,000** lines a second; the most it read in a step was 2,931 lines a second. After the last step it caught up in 49 s.
- **The detector** kept up to **4,000** lines a second; the most it read in a step was 2,963 lines a second. After the last step it caught up in 54 s.

Lines a second, and each consumer's lag growth in lines a second:

| Asked | Redpanda took | Send p95 | log-ingestor read | Its lag grew | Keeps up | Detector read | Its lag grew | Keeps up |
| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| 125 | 127 | 106 ms | 126 | 0 | yes | 128 | -0 | yes |
| 250 | 252 | 105 ms | 252 | 1 | yes | 254 | -2 | yes |
| 500 | 502 | 105 ms | 512 | -0 | yes | 508 | -5 | yes |
| 1,000 | 1,003 | 105 ms | 1,020 | 0 | yes | 1,026 | 2 | yes |
| 2,000 | 2,002 | 104 ms | 2,018 | -1 | yes | 2,024 | 0 | yes |
| 4,000 | 4,002 | 104 ms | 2,931 | 1,105 | **no** | 2,963 | -4 | yes |

Requests Redpanda refused: 0. Requests k6 could not start in time: 0.

CPU, in % of one core (averaged over each step's last 100 s; `docker stats` every 15 s), and the most memory each used:

| Asked | redpanda | log-ingestor | detector | platform-db | correlator | k6 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 125 | 2 % (163 MB) | 3 % (62 MB) | 1 % (77 MB) | 2 % (58 MB) | 0 % (53 MB) | 1 % (29 MB) |
| 250 | 2 % (179 MB) | 9 % (62 MB) | 5 % (84 MB) | 2 % (78 MB) | 4 % (54 MB) | 3 % (30 MB) |
| 500 | 3 % (209 MB) | 9 % (71 MB) | 6 % (101 MB) | 3 % (113 MB) | 2 % (54 MB) | 5 % (31 MB) |
| 1,000 | 5 % (268 MB) | 28 % (82 MB) | 4 % (129 MB) | 5 % (186 MB) | 0 % (54 MB) | 10 % (33 MB) |
| 2,000 | 3 % (385 MB) | 50 % (104 MB) | 23 % (189 MB) | 9 % (232 MB) | 13 % (54 MB) | 22 % (37 MB) |
| 4,000 | 9 % (581 MB) | 83 % (158 MB) | 27 % (253 MB) | 23 % (227 MB) | 13 % (54 MB) | 38 % (39 MB) |

## API latency

After the ingestion test, platform-db held 946,536 log lines, 10 scored minutes, 30 anomalies and 1 incident. k6 signed in once as the demo viewer and asked the dashboard's reads in turn (12 routes, each with the API's defaults and the same share of the requests), at each rate for 60 s. It started each request on time, whether or not earlier ones had been answered, as many dashboards would. A rate is fast enough while every route's p95 is at most 300 ms and no request failed or was dropped.

- **platform-api** was **not fast enough at any rate**. At 10 a second, its slowest route was `incident`, with a p95 of 1,862 ms.
- k6 could start at most 32 requests a second (asked for 50). Past that, all its 200 open requests were waiting for answers, and it dropped the rest.

Each route's p95 in ms, by rate (requests a second, all routes together); over 300 ms in bold:

| Route | 10 | 25 | 50 | 100 | 200 | 400 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `health` | 35 | 86 | **7,975** | **9,733** | **12,579** | **12,632** |
| `scores` | 39 | 73 | **8,005** | **9,698** | **11,993** | **12,609** |
| `logs` | 30 | 65 | **8,026** | **9,649** | **12,450** | **12,637** |
| `logs_rare_word` | **482** | **702** | **8,247** | **9,830** | **12,754** | **12,639** |
| `logs_common_word` | 52 | 93 | **7,907** | **9,729** | **13,041** | **12,636** |
| `logs_of_a_trace` | 41 | 83 | **7,914** | **9,705** | **12,635** | **12,627** |
| `templates` | **1,016** | **1,166** | **8,616** | **9,989** | **13,471** | **12,751** |
| `anomalies` | 41 | 70 | **8,004** | **9,712** | **12,643** | **12,647** |
| `incidents` | 33 | 47 | **8,089** | **9,718** | **12,690** | **12,633** |
| `incident` | **1,862** | **4,854** | **13,007** | **16,169** | **18,533** | **19,153** |
| `drift` | 76 | 128 | **7,910** | **9,545** | **12,539** | **12,632** |
| `model_events` | 40 | 87 | **7,857** | **9,753** | **12,654** | **12,679** |
| All | **1,200** | **3,420** | **10,249** | **12,112** | **13,519** | **12,704** |
| Started a second | 10 | 25 | 32 | 27 | 25 | 26 |
| Failed | 0 | 0 | 0 | 0 | 0 | 0 |
| Dropped | 0 | 0 | 1,101 | 4,396 | 10,501 | 22,445 |
| Fast enough | **no** | **no** | **no** | **no** | **no** | **no** |

CPU, in % of one core (averaged over each step but its first 10 s), and the most memory each used:

| Asked | platform-api | platform-db | k6 |
| ---: | ---: | ---: | ---: |
| 10 | 19 % (84 MB) | 218 % (214 MB) | 3 % (31 MB) |
| 25 | 61 % (81 MB) | 605 % (226 MB) | 10 % (34 MB) |
| 50 | 101 % (105 MB) | 540 % (230 MB) | 12 % (105 MB) |
| 100 | 87 % (117 MB) | 641 % (231 MB) | 10 % (175 MB) |
| 200 | 55 % (124 MB) | 595 % (234 MB) | 16 % (184 MB) |
| 400 | 85 % (121 MB) | 602 % (229 MB) | 15 % (186 MB) |
