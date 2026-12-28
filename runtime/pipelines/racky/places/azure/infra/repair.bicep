// O conserto com o Mac fechado: um job que pede o conserto ao Claude e um que o experimenta, cada um com a própria identidade. Só entra
// no pedido quando a pessoa põe um teto por dia: `fix.py` pendura o repair.json, que é este arquivo compilado, no fim do stack.json.
//
// Ninguém do pipeline começa estes jobs: no Container Apps, quem pode começar um job pode também trocar o que ele roda. Cada um tem uma
// fila, o motor só põe mensagem nela, e é o Azure que olha a fila e abre o contêiner.
targetScope = 'resourceGroup'

type Names = {
  engine: string
  storage: string
  queues: string
  logs: string
  environment: string
}

type Fix = {
  @description('O que `entry.py` recebe, e o nome da fila: think ou judge.')
  does: string
  job: string
  identity: string
  @description('Que pastas ele lê e em quais cria arquivo. Quem escreve é `fix.py`.')
  condition: string
  timeout: int
  cpu: string
  memory: string
  @description('O nome do recurso do Foundry na internet. Vazio para quem não chama modelo nenhum.')
  claude: string
}

param location string
param pipeline string
param tags object
param python string
param names Names
@description('O papel dos dois: um GUID e o nome que aparece no portal.')
param role { id: string, name: string }
param fixes Fix[]

// Os papéis prontos da Microsoft para uma fila: pôr mensagem, tirar mensagem, e dizer quantas há.
var roles = {
  sender: 'c6a89b2d-59bc-44d0-9896-0f6e12d7b80a'
  processor: '8a0f0c08-91a1-4084-bc3d-661d67233fed'
  reader: '19e7f393-937e-4f77-808e-94535e297925'
}

resource engine 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: names.engine
}

resource files 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  name: '${names.storage}/default/files'
}

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: names.logs
}

// Feito para isto: o papel pronto que deixa gravar também deixa apagar o contêiner inteiro. `add` cria arquivo e não grava por cima.
resource access 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: role.id
  properties: {
    roleName: role.name
    description: 'Reads files and adds new ones. Made by Racky for one pipeline.'
    type: 'CustomRole'
    assignableScopes: [resourceGroup().id]
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: [
          'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read'
          'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/add/action'
        ]
        notDataActions: []
      }
    ]
  }
}

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [
  for fix in fixes: {
    name: fix.identity
    location: location
    tags: tags
  }
]

resource reaches 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (fix, i) in fixes: {
    name: guid(files.id, identities[i].id, role.id)
    scope: files
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role.id)
      principalId: identities[i].properties.principalId
      principalType: 'ServicePrincipal'
      conditionVersion: '2.0'
      condition: fix.condition
    }
    dependsOn: [access]
  }
]

// Uma conta só para as duas filas. Na conta do pipeline o motor é dono de toda fila, porque a Microsoft pede isso para as funções, e
// nenhuma condição tira dele o direito de apagar ou recriar uma. Aqui ele não tem nada além de pôr mensagem.
resource account 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.queues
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
}

resource service 'Microsoft.Storage/storageAccounts/queueServices@2023-05-01' = {
  parent: account
  name: 'default'
}

resource queues 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = [
  for fix in fixes: {
    parent: service
    name: fix.does
  }
]

resource takes 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (fix, i) in fixes: {
    name: guid(queues[i].id, identities[i].id, roles.processor)
    scope: queues[i]
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.processor)
      principalId: identities[i].properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource counts 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (fix, i) in fixes: {
    name: guid(queues[i].id, identities[i].id, roles.reader)
    scope: queues[i]
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.reader)
      principalId: identities[i].properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource asks 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (fix, i) in fixes: {
    name: guid(queues[i].id, engine.id, roles.sender)
    scope: queues[i]
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.sender)
      principalId: engine.properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = {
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

resource jobs 'Microsoft.App/jobs@2025-01-01' = [
  for (fix, i) in fixes: {
    name: fix.job
    location: location
    tags: tags
    identity: {
      type: 'UserAssigned'
      userAssignedIdentities: { '${identities[i].id}': {} }
    }
    properties: {
      environmentId: environment.id
      workloadProfileName: 'Consumption'
      configuration: {
        triggerType: 'Event'
        eventTriggerConfig: {
          parallelism: 1
          replicaCompletionCount: 1
          scale: {
            minExecutions: 0 // sem mensagem não há contêiner nenhum
            maxExecutions: 1
            pollingInterval: 30
            rules: [
              {
                name: 'order'
                type: 'azure-queue'
                // `visibleonly`: a mensagem que um contêiner já tirou não abre outro
                metadata: { accountName: account.name, queueName: fix.does, queueLength: '1', queueLengthStrategy: 'visibleonly' }
                identity: identities[i].id
              }
            ]
          }
        }
        replicaTimeout: fix.timeout
        replicaRetryLimit: 0 // começar de novo pagaria duas vezes pelo mesmo conserto
      }
      template: {
        containers: [
          {
            name: 'fix'
            image: 'docker.io/library/python:${python}-slim'
            command: ['python3', '-c']
            args: [loadTextContent('repair.py')]
            resources: { cpu: json(fix.cpu), memory: fix.memory }
            env: [
              { name: 'AZURE_CLIENT_ID', value: identities[i].properties.clientId }
              { name: 'RACKY_PIPELINE', value: pipeline }
              { name: 'RACKY_STORAGE', value: names.storage }
              { name: 'RACKY_QUEUES', value: account.name }
              { name: 'RACKY_FIX', value: fix.does }
              { name: 'RACKY_CLAUDE', value: fix.claude }
            ]
          }
        ]
      }
    }
    dependsOn: [reaches, takes, counts, queues]
  }
]
