#!/bin/sh
# Keys are copied in by the test (docker cp) to /keys before start:
#   /keys/$HOSTKEY        host private key to use (hostA or hostB)
#   /keys/client.pub      the only authorized client key
set -e
install -m 600 "/keys/${HOSTKEY:-hostA}" /etc/ssh/ssh_host_ed25519_key
install -d -o pi -g pi -m 700 /home/pi/.ssh
install -o pi -g pi -m 600 /keys/client.pub /home/pi/.ssh/authorized_keys
# /run/user/1000 exists like on a desktop Linux; XDG_RUNTIME_DIR is NOT set for SSH
# sessions here (UsePAM no), which is what R1 needs.
install -d -o pi -g pi -m 700 /run/user/1000
exec /usr/sbin/sshd -D -e -o HostKey=/etc/ssh/ssh_host_ed25519_key \
  -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o UsePAM=no \
  -o PermitRootLogin=no -o AllowUsers=pi
