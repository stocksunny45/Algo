#!/bin/bash
# Send changed bot code to the Hostinger server and restart the bot there.
# The bot now LIVES ON THE SERVER (191.215.51.70, /opt/alertbot). The PC copy is only for editing.
# Usage (Git Bash, in this folder):  bash deploy_server.sh bot.py messages.py engine.py
set -e
KEY=~/.ssh/sunny_server
SRV=root@191.215.51.70
[ $# -gt 0 ] || { echo "name the files to send"; exit 1; }
for f in "$@"; do python -m py_compile "$f"; done
scp -i $KEY -q "$@" $SRV:/opt/alertbot/
# restart only between market checks (a check runs ~90 s from :x0:25 / :x5:25)
ssh -i $KEY $SRV 'cd /opt/alertbot && chown alertbot: '"$*"' && s=$(( $(date +%-M) % 5 * 60 + $(date +%-S) )); \
  if [ $s -ge 20 ] && [ $s -lt 150 ]; then sleep $((150 - s)); fi; systemctl restart alertbot; sleep 20; \
  systemctl is-active alertbot; curl -s http://127.0.0.1:8080/; echo'
