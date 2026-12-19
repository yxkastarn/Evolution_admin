#!/bin/sh
# Start a throwaway Dovecot IMAP server on 127.0.0.1:10143 for the integration tests.
# Needs dovecot-imapd installed and root (sudo). Account: me@example.com / secret
set -eu
DIR=${1:-/tmp/evolution-mcp-dovecot}
id mailtest >/dev/null 2>&1 || useradd -M -s /usr/sbin/nologin mailtest
mkdir -p "$DIR/run" "$DIR/state" "$DIR/mail"
chown -R mailtest:mailtest "$DIR/mail"
chmod 755 "$DIR"
echo "me@example.com:{PLAIN}secret" > "$DIR/users"
cat > "$DIR/dovecot.conf" <<CONF
protocols = imap
listen = 127.0.0.1
base_dir = $DIR/run
state_dir = $DIR/state
log_path = $DIR/dovecot.log
ssl = no
disable_plaintext_auth = no
auth_mechanisms = plain login
mail_location = maildir:$DIR/mail/%u
passdb {
  driver = passwd-file
  args = scheme=PLAIN username_format=%u $DIR/users
}
userdb {
  driver = static
  args = uid=mailtest gid=mailtest home=$DIR/mail/%u
}
service imap-login {
  inet_listener imap {
    port = 10143
  }
}
namespace inbox {
  inbox = yes
  separator = /
}
CONF
dovecot -c "$DIR/dovecot.conf"
echo "Dovecot running. Run tests with:"
echo "  EVOLUTION_MCP_TEST_IMAP=127.0.0.1:10143 EVOLUTION_MCP_TEST_USER=me@example.com EVOLUTION_MCP_TEST_PASSWORD=secret pytest"
echo "Stop with: doveadm -c $DIR/dovecot.conf stop"
