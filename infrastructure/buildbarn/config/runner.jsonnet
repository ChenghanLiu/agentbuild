// Adapted from Buildbarn bb-deployments, Apache-2.0; see ../UPSTREAM.md.
local common = import 'common.libsonnet';
{
  buildDirectoryPath: '/worker/build',
  global: common.global,
  grpcServers: [{ listenPaths: ['/worker/runner'], authenticationPolicy: { allow: {} } }],
}
