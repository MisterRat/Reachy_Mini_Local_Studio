"""The version of the local-first conversation app Studio installs on the robot.

The conversation runs on the robot (decision 25): our fork of Pollen's
``reachy_mini_conversation_app``, released as ``vX.Y.Z-local[.N]`` with the
installable wheel attached. Studio downloads that wheel on this computer,
checks it against GitHub's SHA-256 and installs it on the robot.
"""

CONVERSATION_REPO = "MisterRat/reachy_mini_conversation_app"
CONVERSATION_REF = "v1.3.1-local.21"
