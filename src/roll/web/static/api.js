// Requests to the server, and the events only the browser sees; tests load it in Node.
async function api(path, data) {
  const lost = (error) => {
    throw Object.assign(error, { reason: 'network' });
  };
  const response = await fetch(
    '/api/' + path,
    data === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Roll': '1' },
          body: JSON.stringify(data),
        },
  ).catch(lost);
  // rl serve: the session ended or the account was turned off.
  if (response.status === 401) location.assign('/login');
  if (!response.ok) {
    const failed = response.status >= 500; // from a crash or nginx, and not JSON
    const { detail, reason, saved, merge } = failed ? {} : await response.json().catch(() => ({}));
    const text = failed ? 'The server could not do this. Try again.' : 'Check the submitted fields.';
    throw Object.assign(Error(typeof detail === 'string' ? detail : text), {
      status: response.status,
      saved, // the roll an earlier request with the same id made
      merge, // the saved film a correction would join
      reason: reason || (failed ? 'server' : 'validation'),
    });
  }
  return response.json().catch(lost);
}

// Reports what only the browser sees, and only if the user allowed it. Fixed words, never what
// was typed or chosen: the server refuses anything else. A failure is nobody's concern.
function track(event, values) {
  if (analytics !== 'on') return;
  fetch('/api/usage', {
    method: 'POST',
    keepalive: true,
    headers: { 'Content-Type': 'application/json', 'X-Roll': '1' },
    body: JSON.stringify({ event, ...values }),
  }).catch(() => {});
}

// A save that ends in an error the user sees. The reason is a code of the server or of api();
// without one the browser failed, for example at drawing the sheet.
async function saving(operation, action) {
  try {
    return await action();
  } catch (error) {
    // too_large is reported by sheet_prepared.
    if (error.reason !== 'too_large') track('save_failed', { operation, reason: error.reason || 'browser' });
    throw error;
  }
}
