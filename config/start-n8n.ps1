$env:N8N_USER_FOLDER = "E:\Agency-of-Agents\n8n-data"
$env:N8N_HOST = "localhost"
$env:N8N_LISTEN_ADDRESS = "127.0.0.1"
$env:N8N_PORT = "5679"
$env:N8N_PROTOCOL = "http"

$env:DB_TYPE = "postgresdb"
$env:DB_POSTGRESDB_HOST = "127.0.0.1"
$env:DB_POSTGRESDB_PORT = "5432"
$env:DB_POSTGRESDB_DATABASE = "n8n_db"
$env:DB_POSTGRESDB_USER = "n8n_user"

$env:N8N_RUNNERS_BROKER_PORT = "5681"
$env:N8N_RUNNERS_BROKER_LISTEN_ADDRESS = "127.0.0.1"

$env:GENERIC_TIMEZONE = "Asia/Kolkata"
$env:N8N_DIAGNOSTICS_ENABLED = "false"

$password = Read-Host "Enter n8n_user password" -AsSecureString
$env:DB_POSTGRESDB_PASSWORD = [System.Net.NetworkCredential]::new("", $password).Password
Remove-Variable password

try {
    n8n start
}
finally {
    Remove-Item Env:DB_POSTGRESDB_PASSWORD -ErrorAction SilentlyContinue
}
