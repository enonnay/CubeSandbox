# CubeSandbox two-runner preflight

This isolated validation branch tests the hosting prerequisites for a
[two-node CubeSandbox validation](https://github.com/TencentCloud/CubeSandbox/pull/2655).
Only owner pushes to this branch on the fork run the two bounded, standard
Ubuntu jobs. It has no dependency on a PR checkout or long-lived credentials.

Each job boots one networkless Linux guest with QEMU and KVM, verifies a serial
marker and open KVM descriptors, and checks XFS, disk and TUN. The two jobs
exchange ephemeral public recipients and sealed UDP endpoint data within
the workflow run. STUN discovers the local mapping. WireGuard is limited to
the other job's test address. Temporary TCP listeners check the intended
control and compute port directions only after an authenticated handshake.

A failed direct connection stops this experiment. There is no relay, repeated
runner selection or benchmark traffic. Even a successful preflight would
still require a separate CubeSandbox deployment, node registration, real
workload and cleanup checks before drawing any conclusions about the PR.
