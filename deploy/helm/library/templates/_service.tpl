{{/*
A service of ours (ADR 0088): its Deployment, the Service that others reach it by, and the
NetworkPolicy that says who they are. A chart's templates/service.yaml is one line,

  {{ include "library.service" . }}

and its values.yaml says the rest. All of the keys it may have:

  port       the port it answers on
  env        settings, by the names of the environment variables. One can use a secret's
             variable: postgresql://orders:$(ORDERS_DB_PASSWORD)@...
  secrets    environment variables from the namespace's Secret (global.secret): the key in it,
             or {key: ..., optional: true}
  migrate    what runs before the service starts, in the same image: its command, and the
             env and secrets it needs, since it gets none of the service's
  probes     paths. live: the process answers, or it is restarted. started: it can begin to
             work; the same path if not given
  resources  as in Kubernetes
  network    from: who may call it, as `name` or `namespace/name`
             to:   whom it may call, and on which port. DNS is always allowed
*/}}
{{- define "library.service" -}}
{{- $keys := list "global" "port" "env" "secrets" "migrate" "probes" "resources" "network" }}
{{- range $key := keys .Values | sortAlpha }}
{{- if not (has $key $keys) }}
{{- fail (printf "%s: no such setting: %s" $.Chart.Name $key) }}
{{- end }}
{{- end }}
{{- include "library.deployment" . }}
---
{{ include "library.address" . }}
---
{{ include "library.networkPolicy" . }}
{{- end }}


{{- define "library.selector" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}


{{- define "library.metadata" -}}
name: {{ .Chart.Name }}
namespace: {{ .Release.Namespace }}
labels:
  {{- include "library.selector" . | nindent 2 }}
  app.kubernetes.io/part-of: log-anomaly-platform
  app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}


{{- define "library.deployment" -}}
{{- $probes := .Values.probes }}
apiVersion: apps/v1
kind: Deployment
metadata:
  {{- include "library.metadata" . | nindent 2 }}
spec:
  # One: a fault is switched on inside one process (ADR 0018), and carts are in its memory.
  replicas: 1
  revisionHistoryLimit: 3
  # The new pod answers before the old one goes.
  strategy:
    type: RollingUpdate
    rollingUpdate: {maxSurge: 1, maxUnavailable: 0}
  selector:
    matchLabels:
      {{- include "library.selector" . | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "library.selector" . | nindent 8 }}
        app.kubernetes.io/part-of: log-anomaly-platform
    spec:
      # None of them talks to Kubernetes.
      automountServiceAccountToken: false
      # Otherwise Kubernetes sets variables such as MLFLOW_PORT=tcp://10.43.0.7:5000 for every
      # Service, and a program with a setting of that name reads it.
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        seccompProfile: {type: RuntimeDefault}
      {{- with .Values.migrate }}
      initContainers:
        - name: migrate
          command: {{ toJson .command }}
          {{- include "library.container" (dict "chart" $ "settings" .) | nindent 10 }}
      {{- end }}
      containers:
        - name: {{ .Chart.Name }}
          {{- include "library.container" (dict "chart" . "settings" .Values) | nindent 10 }}
          ports:
            - {name: http, containerPort: {{ .Values.port }}}
          # Two minutes to start. After that the other two take over.
          startupProbe:
            httpGet: {path: {{ $probes.started | default $probes.live }}, port: http}
            periodSeconds: 2
            timeoutSeconds: 3
            failureThreshold: 60
          readinessProbe:
            httpGet: {path: {{ $probes.live }}, port: http}
            periodSeconds: 5
            timeoutSeconds: 3
            failureThreshold: 2
          livenessProbe:
            httpGet: {path: {{ $probes.live }}, port: http}
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          # The others learn a moment later that a pod is going: until then it still answers.
          lifecycle:
            preStop:
              sleep: {seconds: 5}
      volumes:
        - name: tmp
          emptyDir: {medium: Memory, sizeLimit: 64Mi}
{{- end }}


{{/* What the service's container and its migration have in common. `settings`: the env and the
secrets of the one that is meant. */}}
{{- define "library.container" -}}
{{- $global := .chart.Values.global }}
{{- $name := .chart.Chart.Name -}}
image: {{ required (printf "global.images.%s: which image to run" $name) (get ($global.images | default dict) $name) | quote }}
imagePullPolicy: IfNotPresent
env:
  {{- range $name, $secret := .settings.secrets }}
  {{- $from := kindIs "string" $secret | ternary (dict "key" $secret) $secret }}
  - name: {{ $name }}
    valueFrom:
      secretKeyRef:
        name: {{ $global.secret }}
        key: {{ $from.key }}
        optional: {{ $from.optional | default false }}
  {{- end }}
  {{- range $name, $value := .settings.env }}
  - name: {{ $name }}
    value: {{ $value | quote }}
  {{- end }}
resources:
  {{- toYaml .chart.Values.resources | nindent 2 }}
# As in Compose (ADR 0087): it can change nothing but /tmp, which is in memory.
securityContext:
  readOnlyRootFilesystem: true
  allowPrivilegeEscalation: false
  capabilities: {drop: [ALL]}
volumeMounts:
  - {name: tmp, mountPath: /tmp}
{{- end }}


{{- define "library.address" -}}
apiVersion: v1
kind: Service
metadata:
  {{- include "library.metadata" . | nindent 2 }}
spec:
  selector:
    {{- include "library.selector" . | nindent 4 }}
  ports:
    - {name: http, port: {{ .Values.port }}, targetPort: http}
{{- end }}


{{- define "library.networkPolicy" -}}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  {{- include "library.metadata" . | nindent 2 }}
spec:
  podSelector:
    matchLabels:
      {{- include "library.selector" . | nindent 6 }}
  policyTypes: [Ingress, Egress]
  ingress:
    {{- with .Values.network.from }}
    - from:
        {{- range . }}
        - {{ include "library.peer" . }}
        {{- end }}
      ports:
        - {port: {{ $.Values.port }}}
    {{- else }}
    []
    {{- end }}
  egress:
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}
          podSelector: {matchLabels: {k8s-app: kube-dns}}
      ports:
        - {port: 53, protocol: UDP}
        - {port: 53, protocol: TCP}
    {{- range $peer, $port := .Values.network.to }}
    - to:
        - {{ include "library.peer" $peer }}
      ports:
        - {port: {{ $port }}}
    {{- end }}
{{- end }}


{{/* `name`: a pod of this namespace. `namespace/name`: of that one. */}}
{{- define "library.peer" -}}
{{- $parts := splitList "/" . }}
{{- $peer := dict "podSelector" (dict "matchLabels" (dict "app.kubernetes.io/name" (last $parts))) }}
{{- if gt (len $parts) 1 }}
{{- $_ := set $peer "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" (first $parts))) }}
{{- end }}
{{- toJson $peer }}
{{- end }}
