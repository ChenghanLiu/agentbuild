// Adapted from Buildbarn bb-deployments, Apache-2.0; see ../UPSTREAM.md.
local common = import 'common.libsonnet';
local topology = import 'topology.libsonnet';
local identity = import 'toolchain.generated.json';
function(name) {
  blobstore: {
    actionCache: topology.actionCache,
    contentAddressableStorage: topology.contentAddressableStorage,
  },
  maximumMessageSizeBytes: common.maximumMessageSizeBytes,
  scheduler: { address: 'scheduler:8983' },
  global: common.global,
  buildDirectories: [{
    native: {
      buildDirectoryPath: '/worker/build',
      cacheDirectoryPath: '/worker/cache',
      maximumCacheFileCount: 2000,
      maximumCacheSizeBytes: 64 * 1024 * 1024,
      cacheReplacementPolicy: 'LEAST_RECENTLY_USED',
    },
    runners: [{
      endpoint: { address: 'unix:///worker/runner' },
      concurrency: 1,
      instanceNamePrefix: 'agentbuild',
      platform: {
        properties: [
          { name: 'OSFamily', value: 'linux' },
          { name: 'agentbuild-image-id', value: identity.imageId },
          { name: 'container-image', value: 'docker://' + identity.image },
        ],
      },
      workerId: { hostname: name, host: 'single-docker-desktop-machine', slot: '0' },
    }],
  }],
  inputDownloadConcurrency: 2,
  outputUploadConcurrency: 2,
  directoryCache: { maximumCount: 500, maximumSizeBytes: 1024 * 1024, cacheReplacementPolicy: 'LEAST_RECENTLY_USED' },
}
