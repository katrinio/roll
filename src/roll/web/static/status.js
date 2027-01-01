// The status of a film: a control that shows its lifecycle and the moves the server allows.
const LIFECYCLE = ['available', 'loaded', 'processing', 'archived'];
const statusTitle = (status) => (status === 'loaded' ? 'In camera' : status[0].toUpperCase() + status.slice(1));
const MOVES = {
  'available loaded': 'Load into camera…',
  'loaded processing': 'Finish shooting',
  'processing archived': 'Move to archive',
  'processing loaded': 'Move back one stage',
  'archived processing': 'Move back one stage',
};

// film: status, next (where it can go, from the server), failed_from, failed_comment, and
// quantity for a stock position, where every move takes one film.
// move(to, comment) saves the change and shows the film again. When it fails the control
// opens again with what was typed.
function statusControl(host, film, move, typed) {
  const { status, next, quantity } = film;
  const failed = status === 'failed';
  const stage = (name) => {
    const now = name === status,
      open = next.includes(name);
    const restore = quantity ? 'Restore one film' : film.failed_from ? 'Restore' : 'Restore here';
    const hint = now ? 'Current' : !open ? '' : failed ? restore : MOVES[`${status} ${name}`];
    return `<li><button type="button" class="stage${now ? ' now' : ''}" data-to="${name}"${now ? ' aria-current="step"' : ''}${open ? '' : ' disabled'}><i class="dot"></i><span>${statusTitle(name)}${hint ? `<small>${hint}</small>` : ''}</span></button></li>`;
  };
  const was = film.failed_from ? 'was ' + statusTitle(film.failed_from) : 'previous stage unknown';
  const failure = failed
    ? `<button type="button" class="stage now" aria-current="step" disabled><i class="dot"></i><span>Failed<small>Current · ${was}</small></span></button>
      ${film.failed_comment ? `<p class="why">${esc(film.failed_comment)}<small>Removed when the film is restored</small></p>` : ''}`
    : `<button type="button" class="stage" data-to="failed"><i class="dot"></i><span>Failed<small>${quantity ? 'Mark one film as failed…' : 'Mark as failed…'}</small></span></button>
      <form hidden><label>What happened?<input name="failed_comment" maxlength="512" placeholder="Optional"></label>
        <div class="row"><button class="primary">Mark as failed</button><button type="button" data-act="cancel">Cancel</button></div></form>`;
  host.innerHTML = `<details class="menu status${failed ? ' failed' : ''}"><summary aria-label="Status: ${statusTitle(status)}. Change">${statusTitle(status)}</summary>
    <div><ol aria-label="Film lifecycle">${LIFECYCLE.map(stage).join('')}</ol><div class="fail">${failure}</div></div></details>`;

  const menu = host.querySelector('details'),
    summary = menu.querySelector('summary'),
    form = menu.querySelector('form'),
    fail = menu.querySelector('.fail .stage');
  const ask = (show) => {
    form.hidden = !show;
    fail.hidden = show;
    (show ? form.elements.failed_comment : fail).focus();
  };
  const go = (to, comment = '') => {
    menu.open = false;
    menu.inert = true; // so a second click cannot send the move again
    return run(summary, async () => {
      try {
        await move(to, comment);
        menu.inert = false;
      } catch (error) {
        menu.inert = false;
        if (host.isConnected && comment) reopen(comment);
        throw error;
      }
    });
  };
  const reopen = (comment) => {
    menu.open = true;
    ask(true);
    form.elements.failed_comment.value = comment;
  };
  for (const button of menu.querySelectorAll('.stage')) button.onclick = () => (button === fail ? ask(true) : go(button.dataset.to));
  if (form) {
    form.onsubmit = (e) => {
      e.preventDefault();
      go('failed', form.elements.failed_comment.value.trim());
    };
    form.querySelector('[data-act="cancel"]').onclick = () => ask(false);
    if (typed) reopen(typed);
  }
}
