# Test receiver for ssh-audio-bridge: sshd + python3 + a fake real-time pw-cat.
# Built by tests/test_e2e_ssh.py with context = tests/. Not for production use.
FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-server procps \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 -s /bin/bash pi && usermod -p '*' pi \
 && mkdir -p /run/sshd \
 && rm -f /etc/ssh/ssh_host_*
COPY fakes/pw-cat /usr/local/bin/pw-cat
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod 755 /usr/local/bin/pw-cat /entrypoint.sh
EXPOSE 22
CMD ["/entrypoint.sh"]
