{{- define "agent-workbench.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agent-workbench.fullname" -}}
{{- printf "%s-%s" .Release.Name (include "agent-workbench.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agent-workbench.labels" -}}
app.kubernetes.io/name: {{ include "agent-workbench.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}
