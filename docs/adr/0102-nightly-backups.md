# 102. Every night the databases are copied to a storage that the server cannot read

- **Status:** Accepted. Ends the time without a backup of [ADR 0090](0090-stateful-services-on-kubernetes.md), on the server of [ADR 0097](0097-the-machine-at-oracle.md).
- **Date:** 2026-12-30

## Context

The databases are on the disk of one free machine. If Oracle takes it back, or somebody deletes it, everything is gone: the accounts, the incidents, the shop's orders. Oracle also gives 20 GB of storage for free, which does not depend on the machine.

## Decision

**Each night at 2 o'clock in India, a job copies a database and sends the copy to a bucket at Oracle.** There is one job for `orders-db` and one for `platform-db`. In a chart it is one line, `backup`, and it only exists where `global.backups` has a time: on a server, not on the laptop.

**The server can add copies, and nothing else.** It gets an address that takes files. Nobody can read, list or delete a copy with it, so somebody who breaks into the server cannot take the backups away. The bucket keeps older versions, so sending a file with the same name does not destroy the first one. Terraform makes the address, and the owner seals it like a password ([ADR 0100](0100-sealed-secrets.md)).

**Copies go after 30 nights,** and Oracle deletes them for good 30 nights later.

**`task server:restore` brings one back.** The copy goes into a new database. Only when it is complete, the two change names, and the programs start again, which brings an older copy up to date. The former database stays beside it until the next time.

**Left out are:**

- **The raw log lines and their counts.** They are deleted after a week anyway, and are 9 of 10 bytes.
- **The trials of new models,** since [ADR 0107](0107-the-retraining-by-the-clock.md): they belong to versions in MLflow.
- **MLflow.** Its database is of no use without its files, and `task server:models` brings both.
- **Kafka's messages.** They have been read by then.

### Tried on the laptop

A cluster with the shop, the platform and a real outage in it. Oracle was played by a web server that only takes files.

- **A copy** took 6 seconds, and started by itself at the planned minute.
- **The cluster deleted, and a new one made.** Then both copies were brought back, in 8 seconds. The incident, its anomalies, the scores and the orders were there. All programs answered 25 seconds later, and the next outage was found.
- **The job failed at first, and would have failed every night.** Kubernetes lets a new pod through the network rules a few seconds after it starts, and the copy did not wait. Each new try was a new pod, and too early again. It waits now.
- **The first way back did not work.** `pg_restore --clean` stops at the log tables, which are split by day. It would also have left tables behind that are newer than the copy, and the programs want to make those themselves. Hence the new database.

### What the tests check

`test_backups.py` runs the job's own commands in its own images, against a real Postgres. Then it brings the copy back: into a server that is not ready for it, into one where a program is at work, and twice. `backups.tftest.hcl` checks the bucket and what the address may do. 58 mistakes were planted. Two were missed at first: one showed a step that was not needed, the other has a test now.

## Consequences

- **Up to a day is lost.** For more, the database would have to send every change as it happens, and that needs another program.
- **Nobody is told when a copy fails.** Argo CD shows the entry as "Degraded", and one has to look. If it goes unnoticed for 60 nights, the last good copy is gone too.
- **The backups are in the same account as the machine.** If the account is closed, both are gone. The guide asks the owner to keep a copy at home now and then.
- **The address ends in 2036.** Oracle wants a date. It is also in Terraform's own state, which is in a private bucket.
- **After a restore there is one false incident,** "orders stopping", as after every restart of the shop.
- **Models that are trained on the server** are not copied. The minutes they are trained on are, so new ones can be made ([ADR 0107](0107-the-retraining-by-the-clock.md)).
- **It was not tried at the real Oracle,** for which an account is needed.

## Alternatives considered

- **A copy of the whole disk,** which Oracle can make by itself: five are free. It copies the databases while they write, and can only be brought back as a whole machine.
- **A key to Oracle's storage on the server:** the usual way. It belongs to a person, may do what that person may, and could delete the copies.
- **The machine itself gets the right to write:** no secret at all. But then every program on it has this right, and what sends the copy has to sign each request in Oracle's own way.
- **An own image with both programs in it:** one step instead of two. It would be the eleventh image to build and to update.
- **Operators such as CloudNativePG** copy every change as it happens. They need more memory than the databases here.
