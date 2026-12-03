FROM postgres:17-alpine

RUN apk add --no-cache openssl

COPY entrypoint-tls.sh /usr/local/bin/vocare-postgres-entrypoint
COPY init/ /docker-entrypoint-initdb.d/

RUN chmod 755 /usr/local/bin/vocare-postgres-entrypoint /docker-entrypoint-initdb.d/*.sh

ENTRYPOINT ["vocare-postgres-entrypoint"]
CMD ["postgres"]

