# CubeSandbox two-node concurrency trial

This isolated validation branch runs a
[two-node CubeSandbox test](https://github.com/TencentCloud/CubeSandbox/pull/2655).
Only owner pushes to this branch on the fork trigger the two standard
Ubuntu jobs. The two-node comparison has a 29-minute timeout per runner.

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

Application testing uses pinned builds of PR 79493324, upstream 9caab691
and their common ancestor 17b9018 with the v0.9.1
one-click data plane. The control runner hosts CubeAPI, CubeMaster, MySQL,
Redis, a local Cubelet and the clients. The second runner hosts another
Cubelet. The trial requires two healthy nodes, a compatible template on
each and two successful create/delete cycles. All arms use the same stock
cube-bench binary with a loopback proxy that fixes the target, timeout and
restart policy and, for keyed arms, assigns fresh keys. The second proxy
distributes requests across one or two local Master processes. Total Master
SQL pool limits stay at 20 open and 4 idle. Both nodes remain registered.
The one-target arms pin all requests to the control host. Two-target arms
split requests equally. The script rotates seven arms over three rounds.
Each arm has four warm-up cycles and 100 measured cycles per round at
concurrency four. Public artifacts contain sanitized results and guest IDs.
The version controls use the same PR-initialized disposable database.
