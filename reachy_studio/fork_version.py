"""The version of the local-first fork this Studio is built and tested with.

One value, used twice:

* *Install the local-first daemon* puts this version on the robot,
* the build compiles Studio's web UI against this version's JavaScript SDK.

So the robot always gets the fork version this Studio was checked with.

Updated by the *Follow the fork* workflow (.github/workflows/follow-fork.yml):
when the fork publishes a release (``vX.Y.Z-local``, Pollen's release plus
the fork's changes), that workflow opens a pull request changing this line.
"""

FORK_REF = "v1.16.0-local.11"
