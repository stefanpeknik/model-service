# PostgreSQL on block storage, 2026-12-10

The `model-service` release in rationai-infra-test-ns moved its database claim
`model-service-postgres-data` from `nfs-csi` to `csi-ceph-rbd-du`
(`postgres.storageClassName` in the environment's values). Revisions 59 and 60;
images unchanged (`unit-33d5ff9b`).

## Steps

1. Checked first: all 19 executions were terminal; a render of the chart at
   `fdd6614e` with the environment's values matched revision 58's manifest
   except Secrets; a 1 Gi `csi-ceph-rbd-du` claim in `peknik-ns` bound and ran
   `postgres:16-alpine` as UID 70 with `PGDATA` in its subdirectory (deleted
   afterwards).
2. Scaled `model-service-control-plane` to 0, so nothing wrote.
3. `pg_dump -Fc` of `model_service`; recorded the row count and an MD5 over
   each execution's ID, status and result.
4. Scaled `model-service-postgres` to 0 and deleted the claim. Its volume
   `pvc-cb2ce6b5-45ce-4bc3-98c3-1a2a2fcd5d1a` has reclaim policy `Retain`, so
   it is `Released` with the old data on it.
5. Revision 59: `helm upgrade` with `--set controlPlane.replicas=0` created the
   new claim; `pg_restore --no-owner --exit-on-error` into the empty database.
6. Revision 60: `helm upgrade` without overrides brought the control plane
   back.

## Result

- Row count and checksum match the dump (19 executions, 2 applied migrations).
- The control plane started without migrating and serves
  `GET /v1/executions/<id>` for the latest execution (`succeeded`,
  `prostate-heatmap`).
- No pipeline run was made after the move.

## Left over

The released volume `pvc-cb2ce6b5-…` keeps the old database. Delete it once
the new one has served runs; a cluster admin may be needed, as
`persistentvolumes` are cluster-scoped.

## Moved back the same day

Revisions 61 and 62 moved the claim back to `nfs-csi`, the class the
namespace's other databases use, by the same steps, and the chart dropped
`postgres.storageClassName`: block storage is uncommon on this cluster, and
the shared class is simpler to run. Row count and checksum match again, and
the control plane serves the latest execution. The `csi-ceph-rbd-du` volume
was deleted with its claim (reclaim policy `Delete`).

The released `nfs-csi` volume from before the first move,
`pvc-cb2ce6b5-…`, still holds the same data and can be deleted.
