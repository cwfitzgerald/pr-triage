# The store that the machines share (see DESIGN.md, Store). Make `triage.local.toml` from this file
# with `op inject`; see README.md. Keep that file out of git.
[store]
endpoint = "https://nyc3.digitaloceanspaces.com"
region = "nyc3"
bucket = "cwfitzgerald-pr-triage-database"
access_key = "{{ op://Private/Digital Ocean/pr-triage key id }}"
secret_key = "{{ op://Private/Digital Ocean/pr-triage secret }}"
