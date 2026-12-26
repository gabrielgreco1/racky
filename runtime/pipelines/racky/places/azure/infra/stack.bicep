// Um pipeline inteiro no Azure: um grupo e tudo o que fica nele.
//
// O escopo é a assinatura de propósito: assim o `what-if` roda antes de o grupo existir, e nada nasce antes do sim da pessoa.
// Quem usa é o stack.json, já compilado: com um .bicep na mão, o `az` baixaria o compilador para a pasta da pessoa. Depois de mudar aqui,
// em main.bicep ou em job.py: `python3 -m tests.live.test_azure_bicep write`, com o programa `bicep` no PATH.
targetScope = 'subscription'

import { Functions, Job, Names, Person } from 'main.bicep'

param location string
param pipeline string
param names Names
param person Person
param python string
param functions Functions
param job Job?

var tags = { 'racky-managed': 'true', 'racky-pipeline': pipeline }

resource group 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: names.group
  location: location
  tags: tags
}

module main 'main.bicep' = {
  name: 'racky'
  scope: group
  params: {
    location: location
    pipeline: pipeline
    tags: tags
    names: names
    person: person
    python: python
    functions: functions
    job: job
  }
}

output host string = main.outputs.host
output workspace string = main.outputs.workspace
