{{- define "opcare.name" -}}{{ .Release.Name }}{{- end -}}
{{- define "opcare.labels" -}}
app.kubernetes.io/part-of: opcare
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end -}}
{{- define "opcare.secret" -}}
{{- /* a value kept across upgrades: the existing Secret's, else a new random one */ -}}
{{- $s := lookup "v1" "Secret" .ctx.Release.Namespace (printf "%s-secrets" .ctx.Release.Name) -}}
{{- if and $s (index $s.data .key) -}}{{ index $s.data .key }}{{- else -}}{{ randAlphaNum 24 | b64enc }}{{- end -}}
{{- end -}}
