FROM postgres:15-alpine

ENV POSTGRES_DB=microserver
ENV POSTGRES_USER=appuser
ENV POSTGRES_PASSWORD=CHANGEME_PASSWORD

COPY init.sql /docker-entrypoint-initdb.d/

EXPOSE 5432
