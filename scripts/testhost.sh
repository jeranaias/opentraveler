#!/usr/bin/env bash
# Sourced by the scripts that reach the test machine over ssh. It names no host:
# set these in your own shell (for example in ~/.bashrc), never in the repo.
#
#   OT_TEST_HOST        ssh host name of the test machine
#   OT_TEST_USER        ssh user on the test machine
#   OT_TEST_KEY         path to the ssh private key for that user
#   OT_TEST_WSL_DISTRO  WSL distribution the Linux runs use (Windows test machine)
#
# usage, in a script:  . "<repo>/scripts/testhost.sh"; ot_need OT_TEST_WSL_DISTRO
# ot_need sets OT_SSH (the ssh command, an array, for use under `timeout`) and OT_WSL
# (the WSL prefix); ot_ssh runs one command on the test machine.

ot_need() {
  local v missing=0
  for v in OT_TEST_HOST OT_TEST_USER OT_TEST_KEY "$@"; do
    if [ -z "${!v:-}" ]; then
      echo "error: $v is not set. Set OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY and OT_TEST_WSL_DISTRO for the test machine (docs/TESTBENCH.md, 'The test machine')." >&2
      missing=1
    fi
  done
  [ "$missing" = 0 ] || exit 2
  OT_WSL="wsl -d ${OT_TEST_WSL_DISTRO:-} --"
  OT_SSH=(ssh -i "$OT_TEST_KEY" -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=30
          "$OT_TEST_USER@$OT_TEST_HOST")
}

ot_ssh() {
  "${OT_SSH[@]}" "$@"
}
