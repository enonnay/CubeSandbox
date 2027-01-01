# CubeSandbox two-runner Tailscale preflight

This isolated validation branch checks hosting prerequisites for a
[two-node CubeSandbox test](https://github.com/TencentCloud/CubeSandbox/pull/2655).
Only owner pushes to this branch on the fork trigger the two standard
Ubuntu jobs. Each job has a 12-minute timeout.

Each job boots an isolated Linux guest using QEMU and KVM, verifies its
serial marker and KVM descriptors, and checks XFS, free space and TUN.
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

These are network diagnostics, not application benchmarks. A relay result
is useful for functional testing but unsuitable for a direct-link baseline.
No CubeSandbox services or PR binaries are started in this preflight.
