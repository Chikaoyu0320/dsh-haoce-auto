// Never fall back to earlier JSON log lines after a malformed final result.
export function parseResult(stdout, expectedAction = null) {
  const lines = stdout.trim().split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  if (expectedAction && lines.at(-2) !== '@@EXAM_RESULT@@') return null
  try {
    const result = JSON.parse(lines.at(-1))
    if (typeof result?.ok !== 'boolean') return null
    if (expectedAction && result.action !== expectedAction) return null
    if (!expectedAction && result.ok && !Array.isArray(result.books)) return null
    return result
  } catch {
    return null
  }
}

// Neither the input nor either output stream is safe to persist.
export function safeLog(payload, exitCode, result) {
  return JSON.stringify({
    exitCode, dryRun: payload.dryRun === true,
    parsed: Boolean(result), ok: result?.ok === true,
  }) + '\n'
}
