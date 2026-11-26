#!/bin/sh
# Container start-up. The persistent disk is mounted owned by root, so: give it to the
# unprivileged "pilot" user, prepare the database as that user, then run the web server as that user.
set -e
export HOME=/tmp
mkdir -p /data/private_storage
chown -R pilot:pilot /data
setpriv --reuid=pilot --regid=pilot --init-groups python manage.py migrate --noinput
setpriv --reuid=pilot --regid=pilot --init-groups python manage.py createcachetable
exec setpriv --reuid=pilot --regid=pilot --init-groups "$@"
