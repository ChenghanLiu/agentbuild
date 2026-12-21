// Adapted from Buildbarn bb-deployments, Apache-2.0; see ../UPSTREAM.md.
local common = import 'common.libsonnet';
local topology = import 'topology.libsonnet';
{
  clientGrpcServers: [{ listenAddresses: [':8982'], authenticationPolicy: { allow: {} } }],
  workerGrpcServers: [{ listenAddresses: [':8983'], authenticationPolicy: { allow: {} } }],
  buildQueueStateGrpcServers: [{ listenAddresses: [':8984'], authenticationPolicy: { allow: {} } }],
  contentAddressableStorage: topology.contentAddressableStorage,
  maximumMessageSizeBytes: common.maximumMessageSizeBytes,
  global: common.global,
  executeAuthorizer: { allow: {} },
  modifyDrainsAuthorizer: { allow: {} },
  killOperationsAuthorizer: { allow: {} },
  actionRouter: {
    simple: {
      platformKeyExtractor: { actionAndCommand: {} },
      invocationKeyExtractors: [{ correlatedInvocationsId: {} }, { toolInvocationId: {} }],
      initialSizeClassAnalyzer: { defaultExecutionTimeout: '600s', maximumExecutionTimeout: '1800s' },
    },
  },
  platformQueueWithNoWorkersTimeout: '60s',
}
