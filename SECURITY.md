# Security

## Model

- The sender runs a command on the receiver over SSH, as the configured user. Anyone
  who can edit your config can choose that command (`remote_dir`, `sink_command`,
  `switch_command`), so keep the config private (`chmod 600`).
- Host keys: every connection uses `StrictHostKeyChecking=yes` and `BatchMode=yes`.
  The config refuses ssh options that would weaken this (`StrictHostKeyChecking`,
  `UserKnownHostsFile`, `ProxyCommand`, `KnownHostsCommand`, `LocalCommand`, …). Pin
  a separate file with `known_hosts_file` instead.
- An unknown or changed host key stops the sender (exit 3) without retrying. Enrol keys
  only with `tools/trust-host.sh` and a fingerprint read **on the receiver itself**.
- `remote_host` and `remote_user` can't start with `-`, and the destination always
  follows `--`, so a config value can't become an ssh option.
- The audio is encrypted by SSH. The legacy UDP transport is unauthenticated and
  unencrypted; it's kept only for LAN testing.

## Recommendations

- Use a dedicated SSH key with a passphrase (agent/Keychain), and if possible a
  dedicated receiver user with access only to the audio system.
- If the switch is configured, restrict the key in `authorized_keys`, for example to
  the receiver's address range with `from="…"`.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting ("Report a vulnerability" on the
repository's Security tab) rather than a public issue.
