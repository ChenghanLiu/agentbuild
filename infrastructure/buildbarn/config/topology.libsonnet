// All workers share this single lab CAS/action-cache service.
local grpc = { grpc: { address: 'storage:8980' } };
{
  contentAddressableStorage: grpc,
  actionCache: {
    completenessChecking: {
      backend: grpc,
      maximumTotalTreeSizeBytes: 16 * 1024 * 1024,
    },
  },
}
