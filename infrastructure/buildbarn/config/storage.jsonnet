// Adapted from Buildbarn bb-deployments, Apache-2.0; see ../UPSTREAM.md.
// Combines the frontend routing and single-node persistent storage roles.
local common = import 'common.libsonnet';
local localStore(path, capacityBytes, mapBytes) = {
  keyLocationMapOnBlockDevice: { file: { path: path + '/key_location_map', sizeBytes: mapBytes } },
  keyLocationMapMaximumGetAttempts: 16,
  keyLocationMapMaximumPutAttempts: 64,
  oldBlocks: 2,
  currentBlocks: 6,
  newBlocks: 1,
  blocksOnBlockDevice: {
    source: { file: { path: path + '/blocks', sizeBytes: capacityBytes } },
    spareBlocks: 1,
  },
  persistent: { stateDirectoryPath: path + '/persistent_state', minimumEpochInterval: '300s' },
};
{
  grpcServers: [{ listenAddresses: [':8980'], authenticationPolicy: { allow: {} } }],
  schedulers: { '': { endpoint: {
    address: 'scheduler:8982',
    addMetadataJmespathExpression: |||
      {
        "build.bazel.remote.execution.v2.requestmetadata-bin": incomingGRPCMetadata."build.bazel.remote.execution.v2.requestmetadata-bin"
      }
    |||,
  } } },
  maximumMessageSizeBytes: common.maximumMessageSizeBytes,
  global: common.global,
  contentAddressableStorage: {
    backend: { 'local': localStore('/storage/cas', 1024 * 1024 * 1024, 8 * 1024 * 1024) },
    getAuthorizer: { allow: {} },
    putAuthorizer: { allow: {} },
    findMissingAuthorizer: { allow: {} },
  },
  actionCache: {
    backend: { 'local': localStore('/storage/ac', 8 * 1024 * 1024, 1024 * 1024) },
    getAuthorizer: { allow: {} },
    putAuthorizer: { allow: {} },
  },
  executeAuthorizer: { allow: {} },
}
