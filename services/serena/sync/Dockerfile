# codeintel-serena-sync: санітизовані дзеркала проєктів реєстру (чекаут і робочі дерева) для Serena.
# alpine 3.24.3 — реліз 2026-10-21 (alpinelinux.org/releases.json).
# rsync 3.5.2-r1 — upstream 3.5.2 від 2026-11-04 (8 днів, менше 14): ВИНЯТОК, бо в репозиторії
# alpine v3.24 лежить лише ця версія (старіших apk не зберігає), а 3.5.2 закриває CVE-2026-119741.
# Пін точний: коли репозиторій пересунеться на -r2, збірка впаде, а не поставить інше мовчки.
FROM alpine:3.24.3@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a
RUN apk add --no-cache rsync=3.5.2-r1 && rsync --version | head -1
COPY sync.sh /usr/local/bin/codeintel-sync
ENTRYPOINT ["sh", "/usr/local/bin/codeintel-sync"]
