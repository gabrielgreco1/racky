// O que fica dentro do grupo de um pipeline. Todo nome vem de `names.py`, para o plano dizer o nome exato antes de criar.
targetScope = 'resourceGroup'

@export()
type Names = {
  group: string
  identity: string
  storage: string
  vault: string
  logs: string
  insights: string
  plan: string
  app: string
  environment: string
  job: string
}

@export()
@description('Quem cria. Ganha acesso de leitura e escrita aos dados: é com o login dela que o Racky lê o pipeline daqui do Mac.')
type Person = {
  id: string
  type: 'User' | 'ServicePrincipal'
}

@export()
type Functions = {
  memory: 512 | 2048 | 4096
  @description('Vale para cada função em separado, não para a soma.')
  instances: int
}

@export()
type Job = {
  timeout: int
  playwright: string
  browser: bool
}

param location string
param pipeline string
param tags object
param names Names
param person Person
param functions Functions
param job Job?

// Papéis prontos do Azure: o id é o mesmo em toda conta.
var roles = {
  blobOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  blobContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  queueContributor: '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
  tableContributor: '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
  secretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  metricsPublisher: '3913510d-42f4-4e42-8a64-420c390055eb'
  websiteContributor: 'de139f84-1756-47ae-9be6-808fbbe84772'
  jobsOperator: 'b9a307c4-5aa3-4b52-ba60-2b17c136cd7b'
}

// Uma identidade criada à parte, e não a do próprio app: as permissões dela existem antes do app, e o contêiner usa a mesma.
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.identity
  location: location
  tags: tags
}

// Arquivos, fila e estado ------------------------------------------------------------------------------------------------------------
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.storage
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    allowCrossTenantReplication: false
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }

  resource blobs 'blobServices' = {
    name: 'default'

    resource files 'containers' = {
      name: 'files'
      properties: { publicAccess: 'None' }
    }

    // O Azure guarda aqui o código publicado.
    resource deploy 'containers' = {
      name: 'deploy'
      properties: { publicAccess: 'None' }
    }
  }

  resource queues 'queueServices' = {
    name: 'default'

    resource work 'queues' = { name: 'work' }
    resource poison 'queues' = { name: 'work-poison' }
  }

  resource tables 'tableServices' = {
    name: 'default'

    resource state 'tables' = { name: 'state' }
  }

  resource cleanup 'managementPolicies' = {
    name: 'default'
    properties: {
      policy: {
        rules: [
          for folder in items({ jobs: 7, logs: 30, raw: 90, runs: 90 }): {
            name: folder.key
            enabled: true
            type: 'Lifecycle'
            definition: {
              filters: { blobTypes: ['blockBlob'], prefixMatch: ['files/${folder.key}/'] }
              actions: { baseBlob: { delete: { daysAfterModificationGreaterThan: folder.value } } }
            }
          }
        ]
      }
    }
    dependsOn: [blobs]
  }
}

// Segredos ---------------------------------------------------------------------------------------------------------------------------
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: names.vault
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

// Logs, com teto por dia --------------------------------------------------------------------------------------------------------------
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.logs
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: 1 }
  }
}

resource insights 'Microsoft.Insights/components@2020-02-02' = {
  name: names.insights
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
    DisableLocalAuth: true
  }
}

// As funções -------------------------------------------------------------------------------------------------------------------------
resource plan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: names.plan
  location: location
  tags: tags
  kind: 'functionapp'
  sku: { tier: 'FlexConsumption', name: 'FC1' }
  properties: { reserved: true }
}

resource app 'Microsoft.Web/sites@2024-04-01' = {
  name: names.app
  location: location
  tags: tags
  kind: 'functionapp,linux'
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    siteConfig: {
      minTlsVersion: '1.2'
      appSettings: [
        { name: 'AzureWebJobsStorage__accountName', value: storage.name }
        { name: 'AzureWebJobsStorage__credential', value: 'managedidentity' }
        { name: 'AzureWebJobsStorage__clientId', value: identity.properties.clientId }
        { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: insights.properties.ConnectionString }
        { name: 'APPLICATIONINSIGHTS_AUTHENTICATION_STRING', value: 'ClientId=${identity.properties.clientId};Authorization=AAD' }
        { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
        { name: 'AzureWebJobsDisableHomepage', value: 'true' }
        // Sem isto o Python atende uns cinco webhooks por vez, e o Azure liga outra máquina para o sexto.
        { name: 'PYTHON_THREADPOOL_THREAD_COUNT', value: '16' }
        { name: 'RACKY_PLACE', value: 'azure' }
        { name: 'RACKY_PIPELINE', value: pipeline }
        { name: 'RACKY_STORAGE', value: storage.name }
        { name: 'RACKY_VAULT', value: vault.name }
        { name: 'RACKY_SITE', value: resourceId('Microsoft.Web/sites', names.app) }
        { name: 'RACKY_JOB', value: job == null ? '' : resourceId('Microsoft.App/jobs', names.job) }
      ]
    }
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${storage.properties.primaryEndpoints.blob}${storage::blobs::deploy.name}'
          authentication: { type: 'UserAssignedIdentity', userAssignedIdentityResourceId: identity.id }
        }
      }
      scaleAndConcurrency: {
        instanceMemoryMB: functions.memory
        maximumInstanceCount: functions.instances
        triggers: { http: { perInstanceConcurrency: 16 } }
      }
      runtime: { name: 'python', version: '3.13' }
    }
  }
  dependsOn: [appOnStorage]

  // O `az` publica com o login da pessoa. Usuário e senha de publicação ficam desligados.
  resource scm 'basicPublishingCredentialsPolicies' = {
    name: 'scm'
    properties: { allow: false }
  }

  resource ftp 'basicPublishingCredentialsPolicies' = {
    name: 'ftp'
    properties: { allow: false }
  }
}

// Permissões: o pipeline e a pessoa, cada um só no que é deste pipeline --------------------------------------------------------------
resource appOnStorage 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in [roles.blobOwner, roles.queueContributor, roles.tableContributor]: {
    name: guid(storage.id, identity.id, role)
    scope: storage
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
      principalId: identity.properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource personOnStorage 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in [roles.blobContributor, roles.queueContributor, roles.tableContributor]: {
    name: guid(storage.id, person.id, role)
    scope: storage
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
      principalId: person.id
      principalType: person.type
    }
  }
]

// Escrever segredo, e não só ler: quem renova o login de um app grava o token novo.
resource appOnVault 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, identity.id, roles.secretsOfficer)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.secretsOfficer)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource personOnVault 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, person.id, roles.secretsOfficer)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.secretsOfficer)
    principalId: person.id
    principalType: person.type
  }
}

resource appOnInsights 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(insights.id, identity.id, roles.metricsPublisher)
  scope: insights
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.metricsPublisher)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// O freio: o app se desliga quando passa do teto do dia. O Azure não tem papel pronto menor que este para parar um app. Só vale nele.
resource appOnItself 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(app.id, identity.id, roles.websiteContributor)
  scope: app
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.websiteContributor)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// Só quando algum nó é longo ou precisa de navegador ---------------------------------------------------------------------------------
resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = if (job != null) {
  name: names.environment
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: { customerId: logs.properties.customerId, sharedKey: logs.listKeys().primarySharedKey }
    }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
  }
}

resource container 'Microsoft.App/jobs@2025-01-01' = if (job != null) {
  name: names.job
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: job.?timeout ?? 1
      replicaRetryLimit: 0 // quem tenta de novo é o motor, que sabe quantas vezes
    }
    template: {
      containers: [
        {
          name: 'step'
          image: 'mcr.microsoft.com/playwright/python:v${job.?playwright}-noble'
          command: ['python3', '-c']
          args: [loadTextContent('job.py')]
          resources: { cpu: json('1.0'), memory: '2Gi' }
          env: [
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'PLAYWRIGHT', value: job.?browser ?? false ? job.?playwright : '' }
            { name: 'RACKY_PLACE', value: 'azure' }
            { name: 'RACKY_PIPELINE', value: pipeline }
            { name: 'RACKY_STORAGE', value: storage.name }
            { name: 'RACKY_VAULT', value: vault.name }
          ]
        }
      ]
    }
  }
  dependsOn: [appOnStorage, appOnVault]
}

resource appOnJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (job != null) {
  name: guid(container.id, identity.id, roles.jobsOperator)
  scope: container
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.jobsOperator)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

output host string = app.properties.defaultHostName
output workspace string = logs.properties.customerId
