# CubeSandbox #2655 isolated load tests

Only the owner can start these tests by pushing to the validation branch on
the public fork. Standard ubuntu-24.04 runners only. PR and base binaries
are pinned to 79493324 and 17b9018a. The previous two-node trial is recorded
at revision 84346319.

The KVM workflow screens six candidates and selects five ephemeral hosts.
One candidate exits before joining the test network. Previously incompatible
CPU models can only serve as the second Master. A runs CubeAPI, CubeMaster,
MySQL, Redis, CubeOps, the benchmark driver and one Cubelet. Three other
hosts run Cubelet, and M runs the second Master on a separate VM. Jobs agree
on roles by run, attempt, Tailscale tag, CPUID table size and slot before
deploying any services. The traffic policy for this experiment is limited
to the test tag. Only M receives the generated deployment config over the
encrypted test network. The DB and Redis listeners forward to loopback
only for M. Never point this workflow at existing infrastructure.

Four active compute targets share the same Debian template (1 vCPU,
1024 MiB). The unmodified cube-bench client runs synchronized create-delete
bursts of 10 and 20 with separate warmups, 40 attempts per level and
three rotated rounds. The previous 200-attempt configuration exceeded
the replica wait budget when two-Master bursts took over ten seconds.
Requests target one specific node each, with the two extra requests
at c10 rotating between pairs of hosts. The proxy
balances create requests across active Master processes. SQL connection
limits total 20 per configuration. Metrics record per-request timings,
response categories, guest identifiers, VMM and boot records, DB state
checks, and inter-host transport samples. Results do not include credentials
or host addresses.

The separate control-plane benchmark exercises CubeAPI and instrumented
Go HTTP handlers using a real disposable MySQL instance, a fixed template
lookup and a counted execution stub. It does not start guests.
