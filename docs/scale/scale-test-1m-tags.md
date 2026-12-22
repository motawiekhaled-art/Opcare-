# Scale test — 50 sites × 20,000 tags = 1,000,000 tags

Database sqlite, 2 CPUs, 675 MB peak memory. Built in 9.4 s. 50 customers, 3 people each; 500,000 tags bound to 50,000 equipment.

**Verdict: PASSED**

| Check | Result | Detail |
|---|---|---|
| every tag ingested | pass | 1,000,000 of 1,000,000 tags have a value |
| customer API p95 <= 1000 ms | pass | slowest p95: tags (all of a site) |
| customer API max <= 5000 ms | pass |  |
| no isolation leaks | pass | 10 tenants x 2 people, every answer their own |
| scope refresh <= 10 s | pass | 2.13 s for 500,000 bindings |

Ingest: 1,000,000 values in 42.2 s = **23,689 values/s**.

| API call | n | p50 ms | p95 ms | max ms | largest answer |
|---|---|---|---|---|---|
| me | 20 | 2.7 | 3.8 | 4.2 | 0.2 KB |
| tags (all of a site) | 20 | 482.9 | 574.7 | 750.8 | 3665.2 KB |
| values of 100 tags | 20 | 5.6 | 12.4 | 157.2 | 5.0 KB |
| history of a tag (1 h) | 40 | 3.2 | 5.2 | 5.4 | 0.1 KB |
| alarms | 20 | 4.0 | 5.7 | 6.0 | 0.9 KB |
| alarm summary | 20 | 3.2 | 4.5 | 4.7 | 0.2 KB |
| asset tree | 20 | 217.2 | 305.5 | 407.3 | 222.2 KB |
| asset detail | 40 | 5.8 | 13.6 | 17.4 | 18.4 KB |
| staff: values of 100 tags | 10 | 6.1 | 7.3 | 8.0 | 10.0 KB |
| staff: tags (search) | 10 | 118.5 | 219.7 | 230.6 | 366.6 KB |
