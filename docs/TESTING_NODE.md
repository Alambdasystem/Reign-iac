# Testing Node 1: secured connectivity and smoke-job rollout

This service is a first distributed-node smoke test. It enrolls in the existing
Node Manager, stores a separate Tailscale identity on its own persistent Render
disk, checks reachability to `render-reign-core`, and sends an authenticated
heartbeat through the HTTPS AX endpoint.

It can receive only a fixed `connectivity-smoke` test job. The worker performs
the real Tailscale peer ping and authenticated HTTPS heartbeat, then reports
whether both checks passed with the bounded challenge. It does **not** execute inference,
training, browser, shell or arbitrary jobs. Capability-based dispatch remains
disabled. One successful smoke job adds one non-cash `node-credit` to the local
ledger; no wallet, token, payout, or cryptocurrency transaction is part of this
pilot.

## Rollout sequence

1. Build and validate `services/testing-node/Dockerfile` with the ordinary
   application checks. CI publishes the image only after those checks pass and
   records its immutable image digest.
2. Enroll `testing-node-1` in the signed-in owner Node Manager page with kind
   `render`, label `Testing Node 1`, and no execution capabilities. The
   enrollment token is displayed once. Store it as Render secret
   `REIGN_NODE_TOKEN`; do not put it in Git or a command line.
3. Add the image digest to the existing Render Blueprint as a private background
   worker in Oregon. Give it a dedicated 1 GB disk mounted at
   `/var/data/reign-vault`. Never mount or share Core's disk.
4. Configure the worker's manager URL as the existing AX HTTPS origin, node ID
   `testing-node-1`, and peer `render-reign-core`. Set the node token as a
   secret. Configure a tagged Tailscale auth key privately; after successful
   enrollment, the persistent disk retains the device identity across restarts.
5. Use a distinct Tailscale tag, `tag:reign-render-test`. Its only intended
   access grant is ICMP reachability to `tag:reign-render-core` for the bounded
   ping check. Do not reuse `tag:reign-render-core`, which currently grants
   access to selected Windows SSH endpoints.
6. Verify the worker reports `tailnet_peer: ok` and `heartbeat: ok`; confirm
   the Node Manager lists it online while arbitrary dispatch remains disabled.
7. Queue one Connectivity test from Node Manager. Confirm the worker claims it,
   returns the matching challenge, the job completes, and exactly one node-credit
   appears on the Rewards page.
8. Restart the worker and verify the same Tailscale identity reconnects and its
   heartbeat resumes. Disable the registry entry or suspend the Render worker
   to stop the test.

## Required secrets and settings

- `REIGN_NODE_ID=testing-node-1`
- `REIGN_NODE_TOKEN`: one-time Node Manager enrollment token, stored as a
  Render secret.
- `REIGN_NODE_MANAGER_URL`: HTTPS AX origin only (no path, query, or fragment).
- `REIGN_NODE_PEER=render-reign-core`
- `REIGN_NODE_HEARTBEAT_SECONDS=30`
- `REIGN_TAILSCALE_ENABLED=1`
- `REIGN_TAILSCALE_HOSTNAME=testing-node-1`
- `REIGN_TAILSCALE_TAGS=tag:reign-render-test`
- `REIGN_TAILSCALE_SHIELDS_UP=1` on the worker; inbound worker connections stay blocked.
- `REIGN_TAILSCALE_AUTHKEY`: tagged, short-lived, one-use key stored only in
  Render's secret environment.

The agent uses Tailscale userspace networking and keeps SSH, subnet routes, exit
node, web client, and incoming service listeners disabled. The heartbeat and
fixed test-job control messages use the AX HTTPS origin with the node-specific
credential. Tailscale is independently checked for peer reachability; the Core
peer accepts only traffic allowed by the tailnet ACL (currently ICMP from the
test-node tag), and does not expose its API over Tailscale. Logs contain status,
not credentials or node tokens.

The Training page is currently a read-only readiness view. Fine-tuning is not
enabled. Node credits have no cash value; payouts, wallet custody and token
settlement are not implemented.

## Cost

The proposed smallest Render worker is 0.5 CPU / 512 MB, currently listed at
$7/month, plus approximately $0.25/month for its dedicated 1 GB persistent disk.
Review the current Render plan before applying the Blueprint.

## Promotion boundary

Successful connectivity proves enrollment, identity persistence, and heartbeat
only. Before enabling any compute dispatch, separately design and test signed
job envelopes, capability isolation, artifact validation, quotas, and failure
recovery. Start future rewards with a revocable off-chain ledger and a testnet
settlement only after the node protocol is audited; this smoke worker never
earns or sends real funds.
