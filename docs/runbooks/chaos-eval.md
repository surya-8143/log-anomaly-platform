# Run the chaos campaign and evaluate it

These are your steps for task 5.6. A campaign injects 24 faults into the shop while the whole platform watches. Then `task chaos:eval` checks which faults became incidents, how fast, and how many incidents were false alarms. How faults and incidents are matched is explained in [ADR 0043](../adr/0043-chaos-evaluation.md).

**Cost:** $0.

**Time:** about 15 minutes to set up, then about 4 hours with the laptop awake. The 24 faults take 40 minutes; the quiet gaps between them (5–10 minutes each) are the normal traffic that false alarms are counted against.

**Resources:**

- **RAM:** the stack's memory limits add up to about 5 GB, and it uses less than that. Docker Desktop has 7.75 GB in all, and other projects' containers running at the same time count too.
- **Disk:** platform-db grows by about 200 MB a day of traffic.
- **First start only:** it builds the detector's and the correlator's images, which downloads about 60 MB of Python packages from PyPI.

## 1. Before you start

1. **Plug the laptop in, and stop it from sleeping**, as for the baseline ([shop-baseline.md](shop-baseline.md), step 1). A sleeping laptop stops Docker in the middle of a fault.
2. **Start Docker Desktop.**
3. **Set the fault token.** chaos-controller and the shop's fault hooks need the same secret. Make one:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

   Put it in `.env` as `FAULT_TOKEN=...`. Only you see it; `.env` is never committed.

4. **Optional, Discord alerts.** To get a message for every incident, create a webhook:
   - In Discord, go to your server's **Server Settings → Integrations → Webhooks → New Webhook**.
   - Pick a channel, then **Copy Webhook URL**.
   - Put the URL in `.env` as `DISCORD_WEBHOOK_URL=...`.

   The URL is a secret: anyone who has it can post to the channel. Without it, incidents are only stored and logged.

## 2. Start the stack

```powershell
task up PROFILES=shop,pipeline,ml,detector,chaos
```

This starts:

- the shop and its traffic;
- the pipeline;
- MLflow, which holds the models;
- the detector and the correlator;
- chaos-controller.

The first time, it also builds the detector's and the correlator's images: a few minutes.

## 3. Check that everything is watching

The commands below name services with `--profile "*"`. The detector depends on MLflow, which is in the `ml` profile; without the flag, Compose stops with `no such service: mlflow`.

1. Every container is `Up`, and those with a health check are `healthy`:

   ```powershell
   docker compose ps
   ```

2. The detector loaded both models from MLflow. The line should show `windows_version` and `traces_version`:

   ```powershell
   docker compose --profile "*" logs detector | Select-String "detector started"
   ```

   If the detector keeps restarting and its log names `shop_windows` or `shop_traces` with an HTTP error, MLflow has no champion model. Register them again with `task ml:register-shop`, then run `docker compose --profile "*" restart detector`.

3. The detector is keeping up. `LAG` (messages not read yet, one per log line) should be a few hundred at most. `MEMBERS 0` is normal: the detector assigns itself the partitions instead of joining the group (ADR 0037).

   ```powershell
   docker compose exec redpanda rpk group describe detector
   ```

4. The correlator started. If you set the webhook, its log must **not** say `discord notifications off`:

   ```powershell
   docker compose --profile "*" logs correlator
   ```

   Expect one incident already: the stack's own start. Three shop services starting at once look like a crash, so the detector flags the first minutes (unseen lines such as `payments starting`). Wait until `task correlator:incidents` shows it `resolved`, about 5 minutes, or the fault below joins it.

5. **A first fault, by hand.** This is Phase 5's _done when_: a fault, an incident, a message.

   ```powershell
   task chaos -- db_outage --wait
   task correlator:incidents
   ```

   Within about two minutes of the outage, an incident should be listed (and arrive in Discord). Before you start the campaign, wait until it shows `resolved` (3 minutes after its last anomalous minute, so about 4 minutes after the outage healed).

## 4. Start the campaign

```powershell
task chaos:campaign -- --count 24
```

It prints the plan: each fault, the quiet gap before it, and the planned end. Note the campaign's number. The campaign runs inside chaos-controller, so you can close the terminal. 24 faults are 4 rounds, so each of the 6 scenarios runs 4 times.

## 5. While it runs

Nothing to do. Do not restart containers: a restart in the middle of a fault looks like a fault of its own. To look in now and then:

```powershell
task chaos:campaigns
task correlator:incidents
```

If a fault cannot be injected, the campaign stops there (`failed`, with the reason in `task chaos:campaigns`). Fix the cause, then start a new campaign.

## 6. Evaluate it

When `task chaos:campaigns` shows the campaign `ended`:

```powershell
task chaos:eval
```

It evaluates the latest campaign that ended (`-- --campaign N` for another). It prints the main numbers and writes:

- `docs/results/chaos-eval.md`: the page;
- `ml/reports/chaos/campaign-N.json`: every fault and incident.

Check the page's last section, "How much was watched". If the detector scored well under 95 % of the minutes (the laptop slept, say), run the campaign again.

Then tell Claude. The two files go into a pull request with the results.

## 7. Afterwards

```powershell
task down
```

This stops the stack. The data stays in platform-db's volume, so `task chaos:eval` can run again later. Log lines are kept for 7 days; faults and incidents stay.
