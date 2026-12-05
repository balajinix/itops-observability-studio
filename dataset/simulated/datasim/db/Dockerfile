# Copyright IBM Corp. 2025, 2026
# datasim's own Postgres: the `datasim` schema the simulated estate lives in.
#
# Built from the repository root, because it carries the decomposer from
# ../itbench, which the load-estate Job runs in this image against a corpus on
# the host, and the ITOM estate's generator from ../itom. The image carries the
# code, never the corpus. The entrypoint is a
# copy of the Unified Knowledge Graph DAL's (initdb on an empty volume, then the
# init scripts, then postgres), so the two databases start the same way.
#
# Postgres comes from PGDG on ubi10-minimal, as the DAL's does, and for the same
# reasons (see the Unified Knowledge Graph's ukg/dal/Dockerfile). No GraphQL, no supervisor: one process.
FROM registry.access.redhat.com/ubi10/ubi-minimal:10.2

RUN microdnf update -y \
 && microdnf install -y --nodocs ca-certificates python3 \
 && ARCH="$(uname -m)" \
 && curl -sLo /tmp/pgdg.rpm "https://download.postgresql.org/pub/repos/yum/reporpms/EL-10-${ARCH}/pgdg-redhat-repo-latest.noarch.rpm" \
 && rpm -i --nosignature /tmp/pgdg.rpm \
 # The repo RPM delivers the keys, so it is installed unchecked and the keys
 # are imported at once, before anything else comes from PGDG.
 && for k in /etc/pki/rpm-gpg/PGDG*; do rpm --import "$k"; done \
 && rm -f /tmp/pgdg.rpm \
 && microdnf install -y --nodocs postgresql16-server \
 && microdnf clean all \
 && rm -rf /var/cache/yum /var/cache/dnf /tmp/*

ENV PATH=/usr/pgsql-16/bin:$PATH \
    PGDATA=/var/lib/postgresql/data \
    POSTGRES_DB=datasim \
    # ubi10-minimal ships C and POSIX locales only; the entrypoint's default
    # en_US.UTF-8 would fail initdb here.
    POSTGRES_LOCALE=C.UTF-8

COPY datasim/db/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
COPY datasim/db/schema.sql /docker-entrypoint-initdb.d/01-schema.sql
COPY datasim/db/02-role.sh /docker-entrypoint-initdb.d/02-role.sh
COPY datasim/db/load.py datasim/db/schema.sql /opt/datasim/
COPY datasim/itbench/decompose.py /opt/datasim/itbench/decompose.py
# The ITOM estate's generator: `load.py --itom` runs it, for datasim-itom.
COPY datasim/itom/world.py datasim/itom/estate.py datasim/itom/k8s_view.py \
     datasim/itom/instana_view.py datasim/itom/turbo_view.py datasim/itom/concert_view.py \
     /opt/datasim/itom/

# PGDG's postgres account is uid 26; the volume is created fresh for this
# image, so there is no earlier owner to match. Group 0 and group-readable
# files for an arbitrary uid, as the other images. The chmod is load-bearing:
# the build host's CIS umask of 027 would leave the scripts unreadable.
RUN mkdir -p /var/lib/postgresql/data /var/run/postgresql \
 && chown -R 26:0 /var/lib/postgresql /var/run/postgresql /opt/datasim \
 && chmod -R g+rwX /var/run/postgresql \
 && chmod 0700 /var/lib/postgresql/data \
 && chmod 0755 /usr/local/bin/docker-entrypoint.sh \
 && chmod -R a+rX /docker-entrypoint-initdb.d /opt/datasim

EXPOSE 5432
USER 26
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
