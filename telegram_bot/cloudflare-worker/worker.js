/**
 * Free-tier Cloudflare Worker: Telegram Webhook -> GitHub Actions workflow_dispatch
 * Supports:
 *   - Slash commands: /run, /list, /drop 5 8, /restore 5, /photo 4, /text 4
 *   - Natural Hinglish text: "amar ujala ki 10 december wali news hata do"
 *   - Photo / Screenshot + Caption: circle a news or send a cropped screenshot with caption "ye hata do"
 */
export default {
  async fetch(request, env) {
    if (request.method !== 'POST') return new Response('OK', { status: 200 });
    const update = await request.json().catch(() => null);
    const msg = update?.message;
    if (!msg) return new Response('ignored', { status: 200 });

    const chatId = String(msg.chat?.id || '');
    if (chatId !== String(env.ALLOWED_CHAT_ID || '')) {
      return new Response('unauthorized', { status: 200 });
    }

    const text = (msg.text || msg.caption || '').trim();
    const photoFileId =
      (Array.isArray(msg.photo) && msg.photo.length ? msg.photo[msg.photo.length - 1].file_id : '') ||
      (msg.document?.mime_type?.startsWith('image/') ? msg.document.file_id : '');

    if (photoFileId && !text) {
      await reply(env, chatId, 'Photo mil gaya! Caption mein likh ke dubara bhejo ki kya karna hai (jaise: "ye hata do" ya "ise upar photo row mein daalo").');
      return new Response('ok');
    }

    if (!text && !photoFileId) return new Response('ignored', { status: 200 });

    let action = '';
    let items = '';
    let date = '';

    if (!photoFileId && /^\/(run|build|start)\b/i.test(text)) {
      action = 'run';
      const m = text.match(/\b(\d{4}-\d{2}-\d{2})\b/);
      if (m) date = m[1];
    } else if (!photoFileId && /^\/list\b/i.test(text)) {
      action = 'list';
    } else if (!photoFileId && /^\/drop\b/i.test(text)) {
      action = 'drop';
      items = text.replace(/^\/drop\s*/i, '').trim();
    } else if (!photoFileId && /^\/restore\b/i.test(text)) {
      action = 'restore';
      items = text.replace(/^\/restore\s*/i, '').trim();
    } else if (!photoFileId && /^\/photo\b/i.test(text)) {
      action = 'photo_on';
      items = text.replace(/^\/photo\s*/i, '').trim();
    } else if (!photoFileId && /^\/text\b/i.test(text)) {
      action = 'photo_off';
      items = text.replace(/^\/text\s*/i, '').trim();
    } else if (!photoFileId && /^\/(help|start)\b/i.test(text)) {
      await reply(env, chatId, 'Aap 3 tareeke se change kar sakte ho:\n1) /drop 5 8 (ya /restore 5, /photo 4, /list, /run)\n2) Seedha Hinglish mein likho: "amar ujala ki 10 dec wali hata do"\n3) Collage par circle karke ya screenshot bhejo + caption "ye hata do"');
      return new Response('ok');
    } else {
      // Natural Hinglish text OR photo+caption -> Gemini Vision resolves exact story IDs!
      action = 'smart_edit';
      items = text;
    }

    if (['drop', 'restore', 'photo_on', 'photo_off'].includes(action) && !items) {
      await reply(env, chatId, `Story numbers ya keyword likho, e.g. /${action === 'photo_on' ? 'photo' : action === 'photo_off' ? 'text' : action} 5 8`);
      return new Response('ok');
    }

    const ghRes = await dispatchWorkflow(env, { action, date, items, photoFileId });
    if (!ghRes.ok) {
      const err = await ghRes.text();
      await reply(env, chatId, `GitHub dispatch failed (${ghRes.status}): ${err.slice(0, 200)}`);
      return new Response('err');
    }

    await reply(env, chatId, `Samajh gaya! "${action}"${items ? ` (${items})` : ''} start kar diya hai — 20-45 sec mein updated collage bhej raha hoon...`);
    return new Response('ok');
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      const ghRes = await dispatchWorkflow(env, {
        action: 'run',
        date: '',
        items: '',
        photoFileId: '',
      });
      if (!ghRes.ok && env.ALLOWED_CHAT_ID) {
        const err = await ghRes.text();
        await reply(env, String(env.ALLOWED_CHAT_ID), `Auto 06:45 AM trigger failed (${ghRes.status}): ${err.slice(0, 200)}`);
      }
    })());
  },
};

async function dispatchWorkflow(env, { action, date = '', items = '', photoFileId = '' }) {
  const wf = env.GH_WORKFLOW || 'daily-collage.yml';
  return fetch(`https://api.github.com/repos/${env.GH_REPO}/actions/workflows/${wf}/dispatches`, {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${env.GH_TOKEN}`,
      'Accept': 'application/vnd.github+json',
      'User-Agent': 'ccsu-telegram-worker',
    },
    body: JSON.stringify({
      ref: 'main',
      inputs: { action, date, items, photo_file_id: photoFileId },
    }),
  });
}

async function reply(env, chatId, text) {
  await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ chat_id: chatId, text }),
  });
}
