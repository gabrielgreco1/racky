// GERADO por scripts/gen-app-logos.py a partir de runtime/pipelines/logos/brands.json. NÃO EDITAR.

/// As marcas com logo em `Resources/AppLogos/<id>.svg`. O valor é o id usado nos documentos das telas.
nonisolated public enum DSAppBrand: String, CaseIterable, Sendable {
    case airtable
    case app
    case asana
    case aws
    case awsApiGateway = "aws_api_gateway"
    case awsAthena = "aws_athena"
    case awsCloudformation = "aws_cloudformation"
    case awsCloudwatch = "aws_cloudwatch"
    case awsDynamodb = "aws_dynamodb"
    case awsEc2 = "aws_ec2"
    case awsEcr = "aws_ecr"
    case awsEcs = "aws_ecs"
    case awsEventbridge = "aws_eventbridge"
    case awsFargate = "aws_fargate"
    case awsIam = "aws_iam"
    case awsLambda = "aws_lambda"
    case awsParameterStore = "aws_parameter_store"
    case awsRds = "aws_rds"
    case awsRedshift = "aws_redshift"
    case awsS3 = "aws_s3"
    case awsSecrets = "aws_secrets"
    case awsSqs = "aws_sqs"
    case azure
    case azureContainerApps = "azure_container_apps"
    case azureContainerRegistry = "azure_container_registry"
    case azureFunctions = "azure_functions"
    case azureIdentity = "azure_identity"
    case azureKeyvault = "azure_keyvault"
    case azureLogs = "azure_logs"
    case azureMonitor = "azure_monitor"
    case azurePostgres = "azure_postgres"
    case azureQueue = "azure_queue"
    case azureServiceBus = "azure_service_bus"
    case azureSql = "azure_sql"
    case azureStorage = "azure_storage"
    case azureTable = "azure_table"
    case azureTimer = "azure_timer"
    case azureVm = "azure_vm"
    case bigquery
    case chromium
    case claude
    case clickup
    case codex
    case computer
    case dbt
    case dropbox
    case duckdb
    case email
    case exchangeRates = "exchange_rates"
    case gcp
    case gcpArtifactRegistry = "gcp_artifact_registry"
    case gcpCompute = "gcp_compute"
    case gcpFirestore = "gcp_firestore"
    case gcpFunctions = "gcp_functions"
    case gcpIam = "gcp_iam"
    case gcpLogging = "gcp_logging"
    case gcpPubsub = "gcp_pubsub"
    case gcpRun = "gcp_run"
    case gcpScheduler = "gcp_scheduler"
    case gcpSecrets = "gcp_secrets"
    case gcpSql = "gcp_sql"
    case gcpStorage = "gcp_storage"
    case gcpTasks = "gcp_tasks"
    case github
    case gmail
    case google
    case googleAds = "google_ads"
    case googleAnalytics = "google_analytics"
    case googleCalendar = "google_calendar"
    case googleDrive = "google_drive"
    case googleSheets = "google_sheets"
    case httpApi = "http_api"
    case hubspot
    case intercom
    case jira
    case linear
    case linkedin
    case looker
    case mac
    case mailchimp
    case mcp
    case meta
    case microsoft
    case mixpanel
    case monday
    case mongodb
    case mysql
    case notion
    case outlook
    case playwright
    case postgres
    case python
    case quickbooks
    case salesforce
    case shopify
    case site
    case slack
    case snowflake
    case sql
    case sqlite
    case stripe
    case supabase
    case trello
    case twilio
    case typeform
    case webhook
    case whatsapp
    case wise
    case zendesk

    /// Ícone de serviço da AWS: um quadrado cheio, sem canto redondo. Ocupa a caixa do passo inteira, e ela arredonda os cantos.
    var isTile: Bool {
        switch self {
        case .awsApiGateway, .awsAthena, .awsCloudformation, .awsCloudwatch, .awsDynamodb, .awsEc2, .awsEcr, .awsEcs,
             .awsEventbridge, .awsFargate, .awsIam, .awsLambda, .awsRds, .awsRedshift, .awsS3, .awsSecrets, .awsSqs: true
        default: false
        }
    }
}
