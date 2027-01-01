# CubeSandbox two-node concurrency trial

This isolated validation branch runs a
[two-node CubeSandbox test](https://github.com/TencentCloud/CubeSandbox/pull/2655).
Only owner pushes to this branch on the fork trigger the two standard
Ubuntu jobs. The two-node trial has a 25-minute timeout per runner.

Each job checks KVM, XFS, free space and TUN.
The host joins the test tailnet using GitHub OIDC and the official Tailscale
action. The identity is restricted to this branch and the cube2655 tag.
TS_OAUTH_CLIENT_ID and TS_AUDIENCE are repository Actions secrets.
No private keys, endpoint addresses or node inventory are exchanged as artifacts.

The two jobs identify one another by run, attempt, role and tag. Temporary
listeners bind only to each runner's Tailscale address. Compute connects to
control on TCP 3010 and 8089. Control connects to compute on TCP 9999.
Each connection exchanges a warm-up marker followed by 20 timed echoes.
Path samples distinguish direct links from relays. The Tailscale action
logs out ephemeral nodes at job completion.

Application testing uses a SHA-pinned build of PR 79493324 with the v0.9.1
one-click data plane. The control runner hosts CubeAPI, CubeMaster, MySQL,
Redis, a local Cubelet and the clients. The second runner hosts another
Cubelet. The trial requires two healthy nodes, a compatible template on
each and two successful create/delete cycles. Stock cube-bench uses the
default scheduler. A separate client sends a unique key per request with
two workers pinned to each node. Each trial runs 20 cycles at concurrency
four. The two clients use different timing boundaries and routing.
Do not use this trial to estimate the cost of idempotency.
