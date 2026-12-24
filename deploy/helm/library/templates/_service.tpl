{{/*
A service of ours (ADR 0088): its Deployment, the Service that others reach it by, and the
NetworkPolicy that says who they are; with `scale`, also what changes the number of its copies
and what protects them (ADR 0089). A chart's templates/service.yaml is one line,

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
  scale      min, max: how many copies. cpu: what each may use on average before there is one
             more. Without it there is one copy
  single     true: never two at once, not even during an update
  cache      a folder for files that it can fetch again: they are gone with the pod
  network    from:     who may call it, as `name` or `namespace/name`
             to:       whom it may call, and on which port. DNS is always allowed
             internet: whether it may call addresses outside, by HTTPS
*/}}
{{- define "library.service" -}}
{{- $keys := list "global" "port" "env" "secrets" "migrate" "probes" "resources" "scale" "single" "cache" "network" }}
{{- range $key := keys .Values | sortAlpha }}
{{- if not (has $key $keys) }}
{{- fail (printf "%s: no such setting: %s" $.Chart.Name $key) }}
{{- end }}
{{- end }}
{{- if and .Values.scale .Values.single }}
{{- fail (printf "%s: scale and single contradict each other" .Chart.Name) }}
{{- end }}
{{- include "library.deployment" . }}
---
{{ include "library.address" . }}
---
{{ include "library.networkPolicy" . }}
{{- if .Values.scale }}
---
{{ include "library.scaler" . }}
---
{{ include "library.disruptionBudget" . }}
{{- end }}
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
  {{- if not .Values.scale }}
  # One. The shop: a fault is switched on inside one process (ADR 0018), and carts are in its
  # memory. The platform: a second one would have nothing to do (ADR 0089).
  replicas: 1
  {{- end }}
  revisionHistoryLimit: 3
  {{- if .Values.single }}
  # The old pod is gone before the new one starts. Its lock in the database is not enough: it
  # is lost, unnoticed, when the database restarts (ADR 0089).
  strategy:
    type: Recreate
  {{- else }}
  # The new pod answers before the old one goes.
  strategy:
    type: RollingUpdate
    rollingUpdate: {maxSurge: 1, maxUnavailable: 0}
  {{- end }}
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
          {{- include "library.container" (dict "chart" . "settings" .Values "cache" .Values.cache) | nindent 10 }}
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
        {{- if .Values.cache }}
        - name: cache
          emptyDir: {sizeLimit: 256Mi}
        {{- end }}
{{- end }}


{{/* What the service's container and its migration have in common. `settings`: the env and the
secrets of the one that is meant. `cache`: its folder, if it has one. */}}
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
  {{- with .cache }}
  - {name: cache, mountPath: {{ . }}}
  {{- end }}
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
    {{- if .Values.network.internet }}
    # Every address but the private ones, which the cluster's own are among.
    - to:
        - ipBlock:
            cidr: 0.0.0.0/0
            except: [10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16]
      ports:
        - {port: 443}
    {{- end }}
{{- end }}


{{- define "library.scaler" -}}
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  {{- include "library.metadata" . | nindent 2 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ .Chart.Name }}
  minReplicas: {{ .Values.scale.min }}
  maxReplicas: {{ .Values.scale.max }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target: {type: AverageValue, averageValue: {{ .Values.scale.cpu }}}
{{- end }}


{{/* What moves pods on purpose, such as emptying a machine to update it, takes one at a time. */}}
{{- define "library.disruptionBudget" -}}
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  {{- include "library.metadata" . | nindent 2 }}
spec:
  maxUnavailable: 1
  selector:
    matchLabels:
      {{- include "library.selector" . | nindent 6 }}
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
