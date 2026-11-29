#!/bin/bash
# Put the eTimeOffice login into the project's .env, typed here by you so it never passes through
# chat, shell history or a file in the repository. Run it ON THE SERVER:
#
#     cd ~/myprojectdir && bash deploy/set-etimeoffice-env.sh
#
# It asks for the three values (the password is not shown as you type), replaces any old
# ETIMEOFFICE_* lines in .env, keeps the other lines, and leaves the file readable by you only.
set -e
cd "$(dirname "$0")/.."
ENV_FILE=.env

read -r -p "eTimeOffice corporate id: " CORP
read -r -p "eTimeOffice username: " USERNAME
read -r -s -p "eTimeOffice password (hidden): " PASSWORD
echo
if [ -z "$CORP" ] || [ -z "$USERNAME" ] || [ -z "$PASSWORD" ]; then
    echo "All three are needed; nothing was changed."
    exit 1
fi

touch "$ENV_FILE"
cp "$ENV_FILE" "$ENV_FILE.before-etimeoffice"
grep -v '^ETIMEOFFICE_' "$ENV_FILE.before-etimeoffice" > "$ENV_FILE" || true
{
    printf 'ETIMEOFFICE_CORPORATE_ID=%s\n' "$CORP"
    printf 'ETIMEOFFICE_USERNAME=%s\n' "$USERNAME"
    printf 'ETIMEOFFICE_PASSWORD=%s\n' "$PASSWORD"
} >> "$ENV_FILE"
chmod 600 "$ENV_FILE" "$ENV_FILE.before-etimeoffice"
unset PASSWORD

echo "Saved to $ENV_FILE (the previous file is kept as $ENV_FILE.before-etimeoffice: delete it when all is well)."
echo "Test it with:  source myprojectenv/bin/activate && python manage.py sync_etimeoffice --dry-run"
