{{/* A session sandbox's pod: the tool's image as `valxel session-runner`, under gVisor, no service
account token, a read-only root. `app` labels it (network.yaml and eval-sessions.yaml say where it may
connect); `gatewayHost` is the model gateway it reaches directly. */}}
{{- define "valxel.sessionPodTemplate" -}}
{{- $root := .root -}}{{- $app := .app -}}{{- $gwHost := .gatewayHost -}}
metadata:
  labels:
    app: {{ $app }}
    app.kubernetes.io/instance: {{ $root.Release.Name }}
spec:
  runtimeClassName: {{ $root.Values.sessions.runtimeClassName }}
  serviceAccountName: {{ include "valxel.sessionSA" $root }}
  automountServiceAccountToken: false
  enableServiceLinks: false
  {{- with $root.Values.imagePullSecrets }}
  imagePullSecrets: {{- toYaml . | nindent 8 }}
  {{- end }}
  {{- with $root.Values.sessions.nodeSelector }}
  nodeSelector: {{- toYaml . | nindent 8 }}
  {{- end }}
  {{- with $root.Values.sessions.tolerations }}
  tolerations: {{- toYaml . | nindent 8 }}
  {{- end }}
  # Names with a dot are looked up as they are, not first with the cluster's search domains: the
  # network policy lets a session look up only the names it may reach.
  dnsConfig:
    options:
      - name: ndots
        value: "1"
  securityContext: {{- include "valxel.podSecurity" $root | nindent 8 }}
  containers:
    - name: runner
      image: {{ include "valxel.image" $root }}
      imagePullPolicy: {{ $root.Values.image.pullPolicy }}
      command: ["valxel", "session-runner", "--port", "8081"]
      ports:
        - name: runner
          containerPort: 8081
      env:
        - name: HOME
          value: /work/home
        - name: TMPDIR
          value: /tmp
        # Claude Code's own Bash sandbox, inside gVisor's: user namespaces may not be there.
        - name: VALXEL_AGENT_SANDBOX_WEAKER
          value: "1"
        # The only way out: the egress proxy (registries, and git through its broker). The
        # gateway is reached directly.
        {{- $px := include "valxel.egressProxyUrl" $root }}
        {{- $no := printf "%s,%s,localhost,127.0.0.1" $gwHost (include "valxel.egressProxyHost" $root) }}
        {{- range (list "HTTPS_PROXY" "HTTP_PROXY" "https_proxy" "http_proxy") }}
        - name: {{ . }}
          value: {{ $px | quote }}
        {{- end }}
        - name: NO_PROXY
          value: {{ $no | quote }}
        - name: no_proxy
          value: {{ $no | quote }}
        {{- with $root.Values.sessions.registryMirrors.npm }}
        - name: NPM_CONFIG_REGISTRY
          value: {{ . | quote }}
        {{- end }}
        {{- with $root.Values.sessions.registryMirrors.pypi }}
        - name: PIP_INDEX_URL
          value: {{ . | quote }}
        - name: UV_INDEX_URL
          value: {{ . | quote }}
        {{- end }}
      readinessProbe:
        httpGet: {path: /healthz, port: runner}
        periodSeconds: 5
      resources: {{- toYaml $root.Values.sessions.resources | nindent 12 }}
      securityContext: {{- include "valxel.containerSecurity" $root | nindent 12 }}
      volumeMounts:
        - name: work
          mountPath: /work
        - name: tmp
          mountPath: /tmp
  volumes:
    - name: work
      emptyDir:
        sizeLimit: {{ $root.Values.sessions.workSize }}
    - name: tmp
      emptyDir:
        sizeLimit: 2Gi
{{- end -}}
