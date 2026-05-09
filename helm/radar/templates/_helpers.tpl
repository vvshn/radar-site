{{/*
Expand the name of the chart.
*/}}
{{- define "radar.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Full name: release-name-chart-name (truncated to 63).
*/}}
{{- define "radar.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Chart label values.
*/}}
{{- define "radar.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels applied to every resource.
*/}}
{{- define "radar.labels" -}}
helm.sh/chart: {{ include "radar.chart" . }}
{{ include "radar.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels — used in matchLabels and pod templates.
*/}}
{{- define "radar.selectorLabels" -}}
app.kubernetes.io/name: {{ include "radar.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
ServiceAccount name.
*/}}
{{- define "radar.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "radar.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

# ── PostgreSQL helpers ──────────────────────────────────────────────────────

{{/*
PostgreSQL host.
Bitnami sub-chart → {{ release }}-postgresql
External          → postgres.external.host
*/}}
{{- define "radar.postgresHost" -}}
{{- if .Values.postgresql.enabled -}}
{{- printf "%s-postgresql" .Release.Name -}}
{{- else -}}
{{- .Values.postgres.external.host -}}
{{- end -}}
{{- end }}

{{/*
PostgreSQL port.
*/}}
{{- define "radar.postgresPort" -}}
{{- if .Values.postgresql.enabled -}}
5432
{{- else -}}
{{- .Values.postgres.external.port -}}
{{- end -}}
{{- end }}

{{/*
PostgreSQL database name.
*/}}
{{- define "radar.postgresDatabase" -}}
{{- if .Values.postgresql.enabled -}}
{{- .Values.postgresql.auth.database -}}
{{- else -}}
{{- .Values.postgres.external.database -}}
{{- end -}}
{{- end }}

{{/*
PostgreSQL username.
*/}}
{{- define "radar.postgresUsername" -}}
{{- if .Values.postgresql.enabled -}}
{{- .Values.postgresql.auth.username -}}
{{- else -}}
{{- .Values.postgres.external.username -}}
{{- end -}}
{{- end }}

{{/*
PostgreSQL password — resolved in order:
  1) explicit .Values.postgresql.auth.password / .Values.postgres.external.password
  2) existingSecret lookup (Bitnami or external)
Used only when password is passed inline (no existingSecret).
*/}}
{{- define "radar.postgresPassword" -}}
{{- if .Values.postgresql.enabled -}}
{{- .Values.postgresql.auth.password -}}
{{- else -}}
{{- .Values.postgres.external.password -}}
{{- end -}}
{{- end }}

{{/*
Name of the K8s Secret containing PostgreSQL password.
Bitnami sub-chart creates its own Secret automatically.
External mode: either user-provided existingSecret or our radar-secret.
*/}}
{{- define "radar.postgresSecretName" -}}
{{- if .Values.postgresql.enabled -}}
{{- if .Values.postgresql.auth.existingSecret -}}
{{- .Values.postgresql.auth.existingSecret -}}
{{- else -}}
{{- printf "%s-postgresql" .Release.Name -}}
{{- end -}}
{{- else if .Values.postgres.external.existingSecret -}}
{{- .Values.postgres.external.existingSecret -}}
{{- else -}}
{{- include "radar.fullname" . -}}-secret
{{- end -}}
{{- end }}

{{/*
Key inside the PostgreSQL Secret.
*/}}
{{- define "radar.postgresSecretKey" -}}
{{- if .Values.postgresql.enabled -}}
{{- if .Values.postgresql.auth.existingSecret -}}
password
{{- else -}}
password
{{- end -}}
{{- else if .Values.postgres.external.existingSecret -}}
{{- .Values.postgres.external.existingSecretKey -}}
{{- else -}}
POSTGRES_PASSWORD
{{- end -}}
{{- end }}

# ── Redis helpers ───────────────────────────────────────────────────────────

{{/*
Redis host.
Bitnami sub-chart → {{ release }}-redis-master
External          → redisExternal.host
*/}}
{{- define "radar.redisHost" -}}
{{- if .Values.redis.enabled -}}
{{- printf "%s-redis-master" .Release.Name -}}
{{- else -}}
{{- .Values.redisExternal.host -}}
{{- end -}}
{{- end }}

{{/*
Redis port.
*/}}
{{- define "radar.redisPort" -}}
{{- if .Values.redis.enabled -}}
6379
{{- else -}}
{{- .Values.redisExternal.port -}}
{{- end -}}
{{- end }}

{{/*
Redis password — inline value only.
*/}}
{{- define "radar.redisPassword" -}}
{{- if .Values.redis.enabled -}}
{{- .Values.redis.auth.password -}}
{{- else -}}
{{- .Values.redisExternal.password -}}
{{- end -}}
{{- end }}

{{/*
Name of the K8s Secret containing Redis password.
*/}}
{{- define "radar.redisSecretName" -}}
{{- if .Values.redis.enabled -}}
{{- if .Values.redis.auth.existingSecret -}}
{{- .Values.redis.auth.existingSecret -}}
{{- else -}}
{{- printf "%s-redis" .Release.Name -}}
{{- end -}}
{{- else if .Values.redisExternal.existingSecret -}}
{{- .Values.redisExternal.existingSecret -}}
{{- else -}}
{{- include "radar.fullname" . -}}-secret
{{- end -}}
{{- end }}

{{/*
Key inside the Redis Secret.
*/}}
{{- define "radar.redisSecretKey" -}}
{{- if .Values.redis.enabled -}}
{{- if .Values.redis.auth.existingSecret -}}
{{- .Values.redis.auth.existingSecretPasswordKey -}}
{{- else -}}
redis-password
{{- end -}}
{{- else if .Values.redisExternal.existingSecret -}}
{{- .Values.redisExternal.existingSecretKey -}}
{{- else -}}
REDIS_PASSWORD
{{- end -}}
{{- end }}

# ── Constructed URLs ───────────────────────────────────────────────────────

{{/*
DATABASE_URL — constructed from resolved values.
Only used when password is passed inline. When existingSecret is used,
the application reads DB password from env var and constructs URL itself.
*/}}
{{- define "radar.databaseUrl" -}}
{{- printf "postgresql://%s:%s@%s:%s/%s" (include "radar.postgresUsername" .) (include "radar.postgresPassword" .) (include "radar.postgresHost" .) (include "radar.postgresPort" .) (include "radar.postgresDatabase" .) -}}
{{- end }}

{{/*
REDIS_URL — constructed from resolved values.
*/}}
{{- define "radar.redisUrl" -}}
{{- $pwd := include "radar.redisPassword" . -}}
{{- if $pwd -}}
{{- printf "redis://:%s@%s:%s/0" $pwd (include "radar.redisHost" .) (include "radar.redisPort" .) -}}
{{- else -}}
{{- printf "redis://%s:%s/0" (include "radar.redisHost" .) (include "radar.redisPort" .) -}}
{{- end -}}
{{- end }}

{{/*
True if PostgreSQL password should be stored in our own Secret
(i.e. not using Bitnami sub-chart's secret or an existing external secret).
*/}}
{{- define "radar.needsPostgresSecret" -}}
{{- if .Values.postgresql.enabled -}}
false
{{- else if .Values.postgres.external.existingSecret -}}
false
{{- else -}}
true
{{- end -}}
{{- end }}

{{/*
True if Redis password should be stored in our own Secret.
*/}}
{{- define "radar.needsRedisSecret" -}}
{{- if .Values.redis.enabled -}}
false
{{- else if .Values.redisExternal.existingSecret -}}
false
{{- else -}}
true
{{- end -}}
{{- end }}

{{/*
Name of the application Secret that holds env vars.
When sealedSecret.enabled, the controller creates this Secret.
*/}}
{{- define "radar.appSecretName" -}}
{{- if .Values.sealedSecret.enabled -}}
{{- .Values.sealedSecret.name -}}
{{- else -}}
{{- printf "%s-secret" (include "radar.fullname" .) -}}
{{- end -}}
{{- end }}
