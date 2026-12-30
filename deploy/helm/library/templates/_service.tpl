{{/*
A service (ADR 0088): its Deployment, the Service that others reach it by, and the
NetworkPolicy that says who they are; with `scale`, also what changes the number of its copies
and what protects them (ADR 0089), and `<name>-copies`, a name in DNS that leads to each of
them (ADR 0093); with `volume`, a StatefulSet and its disk (ADR 0090); with `kubernetes`, an
account (ADR 0092).
A chart's templates/service.yaml is one line,

  {{ include "library.service" . }}

and its values.yaml says the rest. All of the keys it may have:

  image      of a program that is not ours. Ours are in global.images
  user       the number of the user it runs as, where the image has none
  args       what it is started with, if not as the image says
  port       the port it answers on. One without a port is called by nobody: it has no
             Service and no probes
  ports      more of them, by name
  env        settings, by the names of the environment variables. One can use a secret's
             variable: postgresql://orders:$(ORDERS_DB_PASSWORD)@...
  secrets    environment variables from the namespace's Secret (global.secret): the key in it,
             or {key: ..., optional: true}
  files      files it reads: where it finds each one, and which of the chart's own it is
  migrate    what runs before the service starts, in the same image: its command, and the
             env and secrets it needs, since it gets none of the service's
  setup      what runs once the service answers, and again when it has changed: the same, with
             files and resources of its own. It may call this service and nobody else
  backup     of a Postgres (ADR 0102): every night a copy of it goes to a storage far away, if
             global.backups says when. without: tables whose rows are left out, or []
  probes     a path, or a command as a list. live: the process answers, or it is restarted.
             ready: it gets requests. started: it can begin to work. Both are the same as
             live if not given
  resources  as in Kubernetes
  scale      min, max: how many copies. cpu: what each may use on average before there is one
             more. Without it there is one copy
  single     true: never two at once, not even during an update
  volume     path, size: a folder on a disk that stays when the pod goes. Needs `user`, who
             owns it. Never two at once, and never restarted for being slow
  scratch    folders it can write to, like /tmp: in memory, and gone with the pod
  kubernetes true: it may talk to Kubernetes, as an account with its name. The account may do
             nothing until a Role somewhere says so
  namespaces where else a name such as `detector` is looked for, after its own namespace
  network    from:     who may call it, as `name` or `namespace/name`, on another port than
                       the first with `:port` after it
             to:       whom it may call, and on which port. DNS is always allowed
             internet: whether it may call addresses outside, by HTTPS
*/}}
{{- define "library.service" -}}
{{- $keys := list "global" "image" "user" "args" "port" "ports" "env" "secrets" "files" "migrate" "setup" "backup" "probes" "resources" "scale" "single" "volume" "scratch" "kubernetes" "namespaces" "network" }}
{{- range $key := keys .Values | sortAlpha }}
{{- if not (has $key $keys) }}
{{- fail (printf "%s: no such setting: %s" $.Chart.Name $key) }}
{{- end }}
{{- end }}
{{- if and .Values.scale (or .Values.single .Values.volume) }}
{{- fail (printf "%s: with single or volume there is one copy, and scale wants more" .Chart.Name) }}
{{- end }}
{{- if and .Values.volume (not .Values.user) }}
{{- fail (printf "%s: volume needs user, who owns the files" .Chart.Name) }}
{{- end }}
{{- include "library.workload" . }}
{{- if .Values.port }}
---
{{ include "library.address" . }}
{{- end }}
---
{{ include "library.networkPolicy" . }}
{{- if .Values.kubernetes }}
---
{{ include "library.account" . }}
{{- end }}
{{- if .Values.files }}
---
{{ include "library.files" (dict "chart" . "name" .Chart.Name "files" .Values.files) }}
{{- end }}
{{- if .Values.setup }}
---
{{ include "library.setup" . }}
{{- end }}
{{- if include "library.isBackedUp" . }}
---
{{ include "library.backup" . }}
{{- end }}
{{- if .Values.scale }}
---
{{ include "library.copies" . }}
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


{{- define "library.labels" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .chart.Release.Name }}
app.kubernetes.io/part-of: log-anomaly-platform
app.kubernetes.io/managed-by: {{ .chart.Release.Service }}
{{- end }}


{{- define "library.metadata" -}}
name: {{ .Chart.Name }}
namespace: {{ .Release.Namespace }}
labels:
  {{- include "library.labels" (dict "chart" . "name" .Chart.Name) | nindent 2 }}
{{- end }}


{{- define "library.workload" -}}
{{- $probes := .Values.probes }}
apiVersion: apps/v1
kind: {{ if .Values.volume }}StatefulSet{{ else }}Deployment{{ end }}
metadata:
  {{- include "library.metadata" . | nindent 2 }}
spec:
  {{- if not .Values.scale }}
  # One. The shop: a fault is switched on inside one process (ADR 0018), and carts are in its
  # memory. The platform: a second one would have nothing to do (ADR 0089). A disk has one
  # user.
  replicas: 1
  {{- end }}
  revisionHistoryLimit: 3
  {{- if .Values.volume }}
  serviceName: {{ .Chart.Name }}
  # Otherwise a broken update cannot be taken back: Kubernetes would wait for the broken pod
  # to become ready before it replaces it. It cannot be changed later.
  podManagementPolicy: Parallel
  # The disk stays when the release is removed: `kubectl delete pvc` is a decision of its own.
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: [ReadWriteOnce]
        resources:
          requests: {storage: {{ .Values.volume.size }}}
  {{- else if .Values.single }}
  # The old pod is gone before the new one starts: two would do the work twice. The lock that
  # some hold in the database is not enough: it is lost, unnoticed, when the database restarts
  # (ADR 0089).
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
      {{- if .Values.files }}
      # A changed file starts a new pod.
      annotations:
        files: {{ include "library.fileTexts" (dict "chart" . "files" .Values.files) | sha256sum }}
      {{- end }}
    spec:
      {{- include "library.pod" (dict "chart" . "name" .Chart.Name "files" .Values.files) | nindent 6 }}
      {{- with .Values.migrate }}
      initContainers:
        - name: migrate
          command: {{ toJson .command }}
          {{- include "library.container" (dict "chart" $ "settings" .) | nindent 10 }}
      {{- end }}
      containers:
        - name: {{ .Chart.Name }}
          {{- with .Values.args }}
          args: {{ toJson . }}
          {{- end }}
          {{- include "library.container" (dict "chart" . "settings" .Values "folders" true) | nindent 10 }}
          {{- if .Values.port }}
          ports:
            - {name: main, containerPort: {{ .Values.port }}}
            {{- range $name, $port := .Values.ports }}
            - {name: {{ $name }}, containerPort: {{ $port }}}
            {{- end }}
          # Two minutes to start. After that the others take over.
          startupProbe:
            {{- include "library.probe" ($probes.started | default $probes.ready | default $probes.live) | nindent 12 }}
            periodSeconds: 2
            failureThreshold: 60
          readinessProbe:
            {{- include "library.probe" ($probes.ready | default $probes.live) | nindent 12 }}
            periodSeconds: 10
            failureThreshold: 2
          {{- if not .Values.volume }}
          livenessProbe:
            {{- include "library.probe" $probes.live | nindent 12 }}
            periodSeconds: 10
            failureThreshold: 3
          {{- end }}
          # The others learn a moment later that a pod is going: until then it still answers.
          lifecycle:
            preStop:
              sleep: {seconds: 5}
          {{- end }}
{{- end }}


{{/* A path to ask for, or a command to run in the container. */}}
{{- define "library.probe" -}}
{{- if kindIs "string" . -}}
httpGet: {path: {{ . }}, port: main}
timeoutSeconds: 3
{{- else -}}
exec: {command: {{ toJson . }}}
timeoutSeconds: 5
{{- end }}
{{- end }}


{{/* What holds for every pod, before its containers. `files`: those of its containers, which
are in the ConfigMap `name`. */}}
{{- define "library.pod" -}}
{{- $values := .chart.Values -}}
# None is given a login to Kubernetes. Who needs one has it as a volume, which its migration
# does not get.
automountServiceAccountToken: false
{{- if $values.kubernetes }}
serviceAccountName: {{ .chart.Chart.Name }}
{{- end }}
# Otherwise Kubernetes sets variables such as MLFLOW_PORT=tcp://10.43.0.7:5000 for every
# Service, and a program with a setting of that name reads it.
enableServiceLinks: false
{{- with $values.namespaces }}
dnsConfig:
  searches:
    {{- range . }}
    - {{ . }}.svc.cluster.local
    {{- end }}
{{- end }}
securityContext:
  runAsNonRoot: true
  seccompProfile: {type: RuntimeDefault}
  {{- with $values.user }}
  runAsUser: {{ . }}
  runAsGroup: {{ . }}
  {{- end }}
  {{- if $values.volume }}
  # The disk becomes this user's, once: Postgres refuses files that others may read, and
  # changing them at every start would allow that.
  fsGroup: {{ $values.user }}
  fsGroupChangePolicy: OnRootMismatch
  {{- end }}
volumes:
  - name: tmp
    emptyDir: {medium: Memory, sizeLimit: 64Mi}
  {{- range $number, $_ := $values.scratch }}
  - name: scratch-{{ $number }}
    emptyDir: {medium: Memory, sizeLimit: 64Mi}
  {{- end }}
  {{- if .files }}
  - name: files
    configMap: {name: {{ .name }}}
  {{- end }}
  {{- if $values.kubernetes }}
  # As Kubernetes itself would give it: the account's token, replaced about once an hour, and
  # what to know Kubernetes by.
  - name: kubernetes
    projected:
      sources:
        - serviceAccountToken: {path: token, expirationSeconds: 3607}
        - configMap: {name: kube-root-ca.crt, items: [{key: ca.crt, path: ca.crt}]}
  {{- end }}
{{- end }}


{{/* What the service's container has in common with those of its migration and its setup.
`settings`: the env, secrets and files of the one that is meant. `folders`: whether it has the
service's own: its disk, its scratch folders and its login to Kubernetes. */}}
{{- define "library.container" -}}
{{- $global := .chart.Values.global }}
{{- $name := .chart.Chart.Name -}}
{{- $ours := get ($global.images | default dict) $name -}}
image: {{ .settings.image | default .chart.Values.image | default $ours | required (printf "global.images.%s: which image to run" $name) | quote }}
imagePullPolicy: IfNotPresent
{{- if or .settings.secrets .settings.env }}
env:
{{- end }}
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
  {{- toYaml (.settings.resources | default .chart.Values.resources) | nindent 2 }}
# As in Compose (ADR 0087): it can change nothing but /tmp, which is in memory.
securityContext:
  readOnlyRootFilesystem: true
  allowPrivilegeEscalation: false
  capabilities: {drop: [ALL]}
volumeMounts:
  - {name: tmp, mountPath: /tmp}
  {{- if .folders }}
  {{- with .chart.Values.volume }}
  - {name: data, mountPath: {{ .path }}}
  {{- end }}
  {{- range $number, $path := .chart.Values.scratch }}
  - {name: scratch-{{ $number }}, mountPath: {{ $path }}}
  {{- end }}
  {{- if .chart.Values.kubernetes }}
  - {name: kubernetes, mountPath: /var/run/secrets/kubernetes.io/serviceaccount, readOnly: true}
  {{- end }}
  {{- end }}
  {{- range $path, $_ := .settings.files }}
  - {name: files, mountPath: {{ $path }}, subPath: {{ base $path }}, readOnly: true}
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
    - {name: main, port: {{ .Values.port }}, targetPort: main}
    {{- range $name, $port := .Values.ports }}
    - {name: {{ $name }}, port: {{ $port }}, targetPort: {{ $name }}}
    {{- end }}
{{- end }}


{{/* The usual address leads to one copy, another each time. This one has no address of its own:
DNS answers with those of all the pods, also of one that is not ready, which is the one to hear
of. */}}
{{- define "library.copies" -}}
{{- $name := printf "%s-copies" .Chart.Name -}}
apiVersion: v1
kind: Service
metadata:
  name: {{ $name }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "library.labels" (dict "chart" . "name" $name) | nindent 4 }}
spec:
  clusterIP: None
  publishNotReadyAddresses: true
  selector:
    {{- include "library.selector" . | nindent 4 }}
{{- end }}


{{- define "library.account" -}}
apiVersion: v1
kind: ServiceAccount
metadata:
  {{- include "library.metadata" . | nindent 2 }}
automountServiceAccountToken: false
{{- end }}


{{/* In its namespace nobody may call anybody, unless a chart says so (ADR 0088). */}}
{{- define "library.defaultDeny" -}}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny
  namespace: {{ .Release.Namespace }}
spec:
  podSelector: {}
  policyTypes: [Ingress, Egress]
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
    {{- range .Values.network.from }}
    {{- $caller := splitList ":" . }}
    - from:
        - {{ include "library.peer" (first $caller) }}
      ports:
        - {port: {{ eq (len $caller) 1 | ternary $.Values.port (last $caller) }}}
    {{- end }}
    {{- if .Values.setup }}
    - from:
        - {{ include "library.peer" (printf "%s-setup" .Chart.Name) }}
      ports:
        {{- range prepend (values (.Values.ports | default dict)) .Values.port }}
        - {port: {{ . }}}
        {{- end }}
    {{- end }}
    {{- if include "library.isBackedUp" . }}
    - from:
        - {{ include "library.peer" (printf "%s-backup" .Chart.Name) }}
      ports:
        - {port: {{ .Values.port }}}
    {{- end }}
    {{- if not (or .Values.network.from .Values.setup (include "library.isBackedUp" .)) }}
    []
    {{- end }}
  egress:
    {{- include "library.dns" . | nindent 4 }}
    {{- range $peer, $port := .Values.network.to }}
    - to:
        - {{ include "library.peer" $peer }}
      ports:
        - {port: {{ $port }}}
    {{- end }}
    {{- if .Values.network.internet }}
    {{- include "library.internet" . | nindent 4 }}
    {{- end }}
    {{- if .Values.kubernetes }}
    # Kubernetes is no pod, so it cannot be named. It is on the machine, on this port, which
    # nobody else here has.
    - to:
        - ipBlock: {cidr: 0.0.0.0/0}
      ports:
        - {port: 6443}
    {{- end }}
{{- end }}


{{- define "library.dns" -}}
- to:
    - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}
      podSelector: {matchLabels: {k8s-app: kube-dns}}
  ports:
    - {port: 53, protocol: UDP}
    - {port: 53, protocol: TCP}
{{- end }}


{{/* Every address but the private ones, which the cluster's own are among. */}}
{{- define "library.internet" -}}
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
        except: [10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16]
  ports:
    - {port: 443}
{{- end }}


{{/* Helm cannot see files outside the chart, so files/ has copies (deploy/tests/test_helm.py
compares them with the originals). */}}
{{- define "library.files" -}}
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ .name }}
  namespace: {{ .chart.Release.Namespace }}
  labels:
    {{- include "library.labels" (dict "chart" .chart "name" .name) | nindent 4 }}
data:
  {{- include "library.fileTexts" . | trim | nindent 2 }}
{{- end }}


{{- define "library.fileTexts" -}}
{{- $chart := .chart }}
{{- range $path, $file := .files }}
{{ base $path }}: {{ $chart.Files.Get $file | required (printf "%s: no such file in the chart: %s" $chart.Chart.Name $file) | toJson }}
{{- end }}
{{- end }}


{{/* A Job cannot be changed, only replaced: its name has a part that follows from what it is. */}}
{{- define "library.setup" -}}
{{- $name := printf "%s-setup" .Chart.Name }}
{{- $files := dict "chart" . "name" $name "files" .Values.setup.files }}
{{- $labels := include "library.labels" (dict "chart" . "name" $name) }}
{{- $pod := include "library.setupPod" $files }}
{{- if .Values.setup.files }}
{{- include "library.files" $files }}
---
{{- end }}
apiVersion: batch/v1
kind: Job
metadata:
  name: {{ $name }}-{{ print $pod (include "library.fileTexts" $files) | sha256sum | trunc 8 }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  # The service may take a while to answer: each try waits twice as long as the last.
  backoffLimit: 10
  template:
    metadata:
      labels:
        {{- $labels | nindent 8 }}
    spec:
      {{- $pod | nindent 6 }}
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ $name }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: {{ $name }}
      app.kubernetes.io/instance: {{ .Release.Name }}
  policyTypes: [Ingress, Egress]
  ingress: []
  egress:
    {{- include "library.dns" . | nindent 4 }}
    - to:
        - {{ include "library.peer" .Chart.Name }}
      ports:
        {{- range prepend (values (.Values.ports | default dict)) .Values.port }}
        - {port: {{ . }}}
        {{- end }}
{{- end }}


{{- define "library.setupPod" -}}
{{- $setup := .chart.Values.setup }}
{{- include "library.pod" . }}
restartPolicy: OnFailure
containers:
  - name: setup
    command: {{ toJson $setup.command }}
    {{- include "library.container" (dict "chart" .chart "settings" $setup) | nindent 4 }}
{{- end }}


{{/* Something, or nothing: Helm has no other answers. */}}
{{- define "library.isBackedUp" -}}
{{- if and .Values.backup ((.Values.global).backups).schedule }}yes{{ end }}
{{- end }}


{{/* First a copy on this machine's disk. Only when that is whole is it sent, by a program that
does not know the password. */}}
{{- define "library.backup" -}}
{{- $name := printf "%s-backup" .Chart.Name }}
{{- $labels := include "library.labels" (dict "chart" . "name" $name) }}
{{- $backups := .Values.global.backups }}
{{- $small := dict "requests" (dict "cpu" "10m" "memory" "32Mi") "limits" (dict "memory" "128Mi") }}
{{- $dump := dict "resources" $small
  "env" (dict "PGHOST" .Chart.Name "PGUSER" .Values.env.POSTGRES_USER "PGDATABASE" .Values.env.POSTGRES_DB "PGCONNECT_TIMEOUT" "10")
  "secrets" (dict "PGPASSWORD" .Values.secrets.POSTGRES_PASSWORD) }}
{{- $send := dict "resources" $small "image" $backups.image
  "env" (dict "DATABASE" .Chart.Name) "secrets" (dict "BACKUP_URL" "backup-url") -}}
{{- /* If the machine was off at that time: as soon as it is back, within half a day. */}}
{{- $when := dict "schedule" $backups.schedule "late" 43200 "longest" 7200 "tries" 5 }}
{{- $pod := include "library.backupPod" (dict "chart" . "dump" $dump "send" $send) }}
{{- include "library.timed" (dict "chart" . "name" $name "labels" $labels "when" $when "pod" $pod) }}
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ $name }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: {{ $name }}
      app.kubernetes.io/instance: {{ .Release.Name }}
  policyTypes: [Ingress, Egress]
  ingress: []
  egress:
    {{- include "library.dns" . | nindent 4 }}
    - to:
        - {{ include "library.peer" .Chart.Name }}
      ports:
        - {port: {{ .Values.port }}}
    {{- include "library.internet" . | nindent 4 }}
{{- end }}


{{- define "library.backupPod" -}}
{{- include "library.pod" (dict "chart" .chart) }}
  - name: copy
    emptyDir: {sizeLimit: 5Gi}
restartPolicy: Never
initContainers:
  - name: dump
    # The rules of the network let a new pod through some seconds after it starts, and each
    # try is a new pod.
    command:
      - sh
      - -euc
      - |
        for _ in $(seq 60); do pg_isready --quiet && break; sleep 1; done
        pg_dump --format=custom --no-password --file=/copy/dump
        {{- range .chart.Values.backup.without }} --exclude-table-data={{ . | squote }}{{ end }}
    {{- include "library.container" (dict "chart" .chart "settings" .dump) | nindent 4 }}
      - {name: copy, mountPath: /copy}
containers:
  - name: send
    # The address is a secret, so it is not in the command, where others could see it.
    command:
      - sh
      - -euc
      - |
        file="$DATABASE/$(date -u +%Y-%m-%dT%H%MZ).dump"
        printf 'url = "%s%s"' "$BACKUP_URL" "$file" |
          curl --config - --upload-file /copy/dump --fail --silent --show-error --retry 5 --retry-connrefused --max-time 1800
        echo "sent $file, $(wc -c < /copy/dump) bytes"
    {{- include "library.container" (dict "chart" .chart "settings" .send) | nindent 4 }}
      - {name: copy, mountPath: /copy, readOnly: true}
{{- end }}


{{/* What runs at certain times. `when`: schedule, as in cron and in UTC; late: how many seconds
after that it may still begin; longest: how many it may take; tries: how often it is tried
again. */}}
{{- define "library.timed" -}}
apiVersion: batch/v1
kind: CronJob
metadata:
  name: {{ .name }}
  namespace: {{ .chart.Release.Namespace }}
  labels:
    {{- .labels | nindent 4 }}
spec:
  schedule: {{ .when.schedule | quote }}
  timeZone: Etc/UTC
  concurrencyPolicy: Forbid
  startingDeadlineSeconds: {{ .when.late | int }}
  successfulJobsHistoryLimit: 1
  failedJobsHistoryLimit: 3
  jobTemplate:
    metadata:
      # So that `task k8s:up` can tell such a run from what it has to wait for (scripts/k8s.py).
      labels: {app.kubernetes.io/name: {{ .name }}, timed: "yes"}
    spec:
      backoffLimit: {{ .when.tries | int }} # each try waits twice as long as the last
      activeDeadlineSeconds: {{ .when.longest | int }}
      template:
        metadata:
          labels:
            {{- .labels | nindent 12 }}
        spec:
          {{- .pod | nindent 10 }}
{{- end }}


{{/*
What runs at certain times and then ends (ADR 0107), instead of a service: a CronJob for each of
`jobs`, and one NetworkPolicy for them all. A chart's templates/jobs.yaml is one line,

  {{ include "library.timetable" . }}

and its values.yaml has

  jobs       by name: schedule, late, longest and tries, as library.timed takes them, and args,
             what it is started with
  image, env, secrets, resources, network.to   as for a service, and the same for all of them
*/}}
{{- define "library.timetable" -}}
{{- range $key := keys .Values | sortAlpha }}
{{- if not (has $key (list "global" "image" "env" "secrets" "jobs" "resources" "network")) }}
{{- fail (printf "%s: no such setting: %s" $.Chart.Name $key) }}
{{- end }}
{{- end }}
{{- $labels := include "library.labels" (dict "chart" . "name" .Chart.Name) }}
{{- range $name, $job := .Values.jobs }}
{{- range $key := list "schedule" "args" "late" "longest" "tries" }}
{{- if not (hasKey $job $key) }}
{{- fail (printf "%s: the job %s needs %s" $.Chart.Name $name $key) }}
{{- end }}
{{- end }}
{{- $pod := include "library.timetablePod" (dict "chart" $ "job" $job) }}
{{ include "library.timed" (dict "chart" $ "name" (printf "%s-%s" $.Chart.Name $name) "labels" $labels "when" $job "pod" $pod) }}
---
{{- end }}
{{ include "library.networkPolicy" . }}
{{- end }}


{{- define "library.timetablePod" -}}
{{- include "library.pod" (dict "chart" .chart) }}
restartPolicy: Never
containers:
  - name: {{ .chart.Chart.Name }}
    args: {{ toJson .job.args }}
    {{- include "library.container" (dict "chart" .chart "settings" .chart.Values) | nindent 4 }}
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
