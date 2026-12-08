# Environments: production, staging and local

The SDLC tool runs in three environments, all built from the same images and settings:

- **Production**: a tools cluster that runs the tool and builds and serves each workspace's
  clusters.
- **Staging**: a copy of the tool for trying a new version before production, beside a
  stand-in workspace.
- **Local**: the whole tool on one laptop, with products running on the same Docker.

Two roles run through this page, whoever fills them:

- **The operator** runs the tool, in **the tool's accounts**.
- **A workspace** is a team whose products the tool builds. Its products run in
  **the workspace's accounts**, which the workspace owns.

A business that runs the tool for its own products fills both roles. Keep the tool's account apart
from the workspace's accounts anyway, so the tool's credentials never sit next to the products'.

Related pages: [self-hosted install and upgrade](../self-hosted.md),
[the three ways to run the tool](../adr/0007-deployment-tiers.md) (laptop, single VM, cluster),
[releases and support](../releases.md).

## Who owns what

| Layer | Owns | Lives in | Changed through |
| --- | --- | --- | --- |
| The tool (its operator) | The SDLC tool, OpenChoreo's control plane, the rules and templates | The tool's accounts: tools, and optionally security (audit logs) and staging | platform-foundation, applied by the operator; Flux on the tools cluster |
| A workspace | Its two clusters and the software they share: the mesh, certificates, secrets, the catalog's providers, telemetry | The workspace's own non-production and production accounts | The tool builds the clusters and keeps their shared software in step; the workspace admin approves each update |
| A product | What runs in its namespaces: components, databases, queues, its sign-in realm | Namespaces on the workspace's clusters | The feature's own change set, promoted from dev to staging to production |

A workspace's products share its two clusters. A product that holds PHI or payment data gets its
own pair of accounts and clusters, and its production keys stay in an HSM.

## Production

One tools cluster runs the tool. Every workspace gets a non-production and a production cluster in
its own accounts.

```mermaid
flowchart TB
  subgraph tool["The tool's account"]
    subgraph tc["Tools cluster"]
      oc["OpenChoreo control plane<br/>releases, promotion, catalog"]
      sdlc["SDLC tool<br/>agents, gates, delivery"]
      gw["LLM gateway<br/>the only holder of model keys"]
      ses["Agent sessions<br/>a sandboxed pod each"]
      aud["Audit<br/>Kafka and the sink"]
      obs["Observability<br/>Langfuse, Grafana"]
      ctl["Controllers and Flux"]
    end
    svc["Managed services<br/>PostgreSQL, keys, archives"]
  end

  subgraph ws["A workspace's accounts"]
    subgraph np["Non-production cluster"]
      npshared["Shared: OpenChoreo agents, mesh,<br/>certificates, secrets, catalog, telemetry"]
      npa["Product A: dev"]
      npa2["Product A: staging"]
      npb["Product B: dev"]
      npb2["Product B: staging"]
    end
    subgraph pr["Production cluster"]
      prshared["Shared: OpenChoreo agents, mesh,<br/>certificates, secrets, catalog, telemetry"]
      pra["Product A: production"]
      prb["Product B: production"]
    end
  end

  sdlc -- "builds the clusters" --> np
  sdlc -- "builds the clusters" --> pr
  npshared -. "agents dial in for releases" .-> oc
  prshared -. "agents dial in for releases" .-> oc
```

- **The tools cluster** holds everything that runs the tool. Its database, keys and archives are
  managed services in the same account.
- **The tool reaches a workspace's accounts** only through the identity the workspace granted
  when it connected them (no long-lived key). The workspace's data never leaves those accounts.
- **Each workspace cluster** carries one set of shared software, and each product gets its own
  namespace per environment. OpenChoreo applies a product's release only into that product's
  namespace, and the mesh and network policies keep products' namespaces apart.

### Clusters and planes

A cluster is one Kubernetes cluster in one cloud account. A plane is a role OpenChoreo gives part
of a cluster, installed in a namespace of its own. Turning on a plane never adds a cluster.

| Plane | Cluster | Namespace | Talks to |
| --- | --- | --- | --- |
| Control plane | The tools cluster | `openchoreo-control-plane` | Every other plane's agent dials in over mTLS; nothing dials out to a workspace |
| Data plane | Each workspace cluster | `openchoreo-data-plane` | Its agent dials the control plane and applies each release into its product's namespace |
| Observability plane | Each workspace cluster | `openchoreo-observability-plane` | Its agent dials the control plane; the tool reads its observer at `observer.<domain>` |

Everything else in a cluster is ordinary cluster software, not a plane: controllers
(cert-manager, External Secrets, Istio, kgateway), the Crossplane catalog, product telemetry, and
in the tools cluster the SDLC tool itself.

## Staging

Staging is a copy of the tool for trying a new version before production, beside a stand-in
workspace in two sandbox accounts. It's optional: an operator can install only released versions,
or bring staging up before each upgrade.

```mermaid
flowchart LR
  up["staging.sh up"] --> check["Install the new version<br/>and check it"] --> down["staging.sh down"]

  subgraph stg["Staging account"]
    scl["Staging cluster<br/>the version under test"]
    kept["Kept between runs<br/>network, keys, archives,<br/>database (stopped)"]
  end
  subgraph sbx["Sandbox workspace: a stand-in"]
    snp["sandbox-nonprod account"]
    sp["sandbox-prod account"]
  end
  scl -- "builds and checks" --> snp
  scl -- "builds and checks" --> sp
```

During a run, the staging tool builds the sandbox workspace's clusters exactly as production
builds a real workspace's, so a new version is tried on the same path before it reaches
production. Between runs the cluster is removed and the database stopped, so staging costs
little while idle:

```sh
scripts/staging.sh <cloud> up        # in platform-foundation
scripts/staging.sh <cloud> status
scripts/staging.sh <cloud> down
```

`LIFECYCLE=idle` keeps the cluster between runs, with no nodes, for faster runs.

## Local

The laptop tier runs the whole tool on one machine, with live models and real GitHub, and
deploys products to the same Docker. See [the laptop guide](../../src/valxel_sdlc/laptop/bundle/README.md).

```mermaid
flowchart TB
  subgraph laptop["Your laptop: valxel dev up"]
    subgraph tool["The tool, in Docker Compose"]
      api["api<br/>API and web app"]
      worker["worker<br/>agents and builds"]
      llm["llm-gateway<br/>holds the model key"]
      audit["kafka, audit-sink"]
      pg["postgres"]
    end
    subgraph products["Your products, on the same Docker"]
      dev["development"]
      stg["staging"]
      prod["production"]
    end
  end
  worker -- deploys --> products
  worker --> gh["GitHub<br/>repos and pull requests"]
  llm --> model["Model API"]
```

- Only the LLM gateway holds the model key.
- Only the worker and the session launcher can reach Docker.
- Each product environment runs as its own Compose project on a fixed local port
  (`valxel dev urls`).
- To test against OpenChoreo itself, `VALXEL_LOCAL_RUNTIME=openchoreo` runs it in a local k3d
  cluster (`valxel dev cluster up`).
- Laptop builds are unsigned, so strict mode keeps them out of the single-VM and cluster tiers.

## How changes move

Every change is either infrastructure and configuration (accounts, clusters, what runs on every
cluster) or software (the tool itself, a product's code), and it lands either on the tool or in a
workspace.

|  | The tool | A workspace |
| --- | --- | --- |
| **Infrastructure and configuration** | 1. Initial setup of the tool<br/>2. A tools cluster change | 3. Initial setup of a workspace<br/>4. Shared cluster software<br/>5. A feature's infrastructure |
| **Software** | 6. A new version of the tool | 7. A product feature |

### Infrastructure and configuration

| # | Change | Started by | Path | Approved by | Lands in |
| --- | --- | --- | --- | --- | --- |
| 1 | Initial setup of the tool (once) | The operator | Bootstrap scripts make the accounts and state; OpenTofu applies the tool's stacks; Flux then installs the tools cluster's software | The operator, at each apply | The tool's accounts |
| 2 | A tools cluster change (network, database, keys, its layout) | A platform-foundation pull request | CI plans; after merge, OpenTofu applies; Flux applies layout changes | The operator, in the tools environment | The tool's account |
| 3 | Initial setup of a workspace (once) | The workspace owner, guided at inception | The owner makes two accounts and connects each; at the first product gate the tool builds both clusters and registers them with OpenChoreo | The owner (connect), a person at the product gate | The workspace's accounts |
| 4 | Shared cluster software (mesh, certificates, catalog, telemetry) | A new version of the tool | A platform-update track per workspace, non-production before production | The workspace admin | Every cluster in that workspace |
| 5 | A feature's infrastructure (a database, a queue, an API's access model) | The feature's change set | OpenChoreo Resources promoted with the feature, dev to staging to production | A person, for production | That product's namespaces |

### Software

| # | Change | Started by | Path | Approved by | Lands in |
| --- | --- | --- | --- | --- | --- |
| 6 | A new version of the tool | A published release | The operator pins it in `releases.yaml` (optionally after a staging run); Flux rolls the tools cluster forward | The operator | The tools cluster |
| 7 | A product feature | The product's change set | OpenChoreo builds the image and a release, promoted dev to staging to production | A person, for production | That product's namespaces |

### Deployment paths

```mermaid
flowchart LR
  subgraph toolpath["The tools cluster"]
    pf["platform-foundation<br/>merged, CI green"] --> ok1["The operator approves"] --> tofu["OpenTofu apply<br/>account, network, cluster"] --> tc["Tools cluster"]
    pf --> flux["Flux pulls the layout<br/>and releases.yaml"] --> tc
  end
  subgraph productpath["A product's feature"]
    repo["Product repo<br/>change set merged"] --> build["OpenChoreo builds<br/>the image and a release"] --> pdev["Non-production cluster<br/>the product's dev namespace"] --> pstg["The product's<br/>staging namespace"] --> ok2["A person approves"] --> pprod["Production cluster<br/>the product's namespace"]
  end
```

The tools cluster is deployed in two halves: the operator applies its infrastructure with
OpenTofu, and Flux on the cluster pulls everything that runs on it. A product never goes through
platform-foundation: its merged change set becomes an OpenChoreo release that each cluster's agent
applies into that product's namespaces only. Nothing in a product's path touches the tool's
accounts, and nothing in the tool's path changes a workspace's clusters without its admin's
approval.
