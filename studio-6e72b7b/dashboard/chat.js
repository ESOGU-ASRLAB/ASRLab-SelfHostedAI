'use strict';

window.createStudioChat = ({ request, unlock }) => {
  const { t, chatText } = window.studioI18n;
  const get = id => document.getElementById('chat-' + id);
  const labels = {
    chat: 'Write a message…',
    completion: 'Write the start of the text to complete…',
    translation: 'Specify the target language and enter the text to translate…',
  };
  const examples = {
    chat: [['Explain code', 'Explain this code step by step.\n\n'],
      ['Summarize text', 'Summarize the following text in three bullet points.\n\n'],
      ['Make a plan', 'Make an actionable plan for the following goal.\n\n']],
    completion: [['Continue a paragraph', 'On the first warm days of spring in Anatolia'],
      ['Complete code', 'In Python, you can create a list with square brackets. Example\n\n']],
    translation: [['Translate to Turkish', 'Translate the following text into Turkish.\n\n'],
      ['Translate to English', 'Translate the following text into English.\n\n']],
  };
  let catalog = [];
  let chats = [];
  let current;
  let active = false;
  let unlocked = false;
  let viewingCatalog = false;
  let pending = null;
  let statusMessage = '';
  let loginError = '';

  const model = () => catalog.find(item => item.id === get('model').value);
  const effort = () => document.querySelector('[name="chat-effort"]:checked').value;
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  };

  function status(message = '', error = false) {
    statusMessage = message;
    get('status').textContent = chatText(message);
    get('status').dataset.error = String(error);
  }

  function scrollDown() {
    get('scroll').scrollTop = get('scroll').scrollHeight;
  }

  function controls() {
    const pick = model();
    get('model').disabled = Boolean(pending) || !catalog.some(item => item.ready);
    get('send').disabled = Boolean(pending) || !pick?.ready || !get('input').value.trim();
    get('stop').hidden = !pending;
    get('new').disabled = Boolean(pending);
    document.querySelectorAll('[name="chat-effort"]').forEach(input => { input.disabled = Boolean(pending); });
    get('history').querySelectorAll('button').forEach(button => { button.disabled = Boolean(pending); });
    get('input').placeholder = t(labels[pick?.mode || 'chat']);
    const high = effort() === 'high';
    get('profile-note').textContent = !pick?.ready ? '' : t(pick.mode === 'chat'
      ? (high ? 'More context and a longer reply.' : 'Shorter replies and lower memory use.')
      : (high ? 'Longer input and output.' : 'Shorter input and output.'));
  }

  function renderSuggestions() {
    const items = examples[model()?.mode || 'chat'];
    const buttons = items.map(([label, prompt]) => {
      const button = element('button', t(label));
      button.type = 'button';
      button.onclick = () => {
        const text = prompt.trimEnd();
        get('input').value = t(text) + prompt.slice(text.length);
        get('input').focus();
        controls();
      };
      return button;
    });
    get('suggestions').replaceChildren(...buttons);
  }

  function newChat() {
    if (pending) return;
    if (!current || current.messages.length) current = { title: '', messages: [] };
    get('input').value = '';
    status();
    renderChat();
    get('input').focus();
  }

  function renderHistory() {
    get('history').replaceChildren(...chats.map(chat => {
      const row = element('li');
      const button = element('button', chat.title);
      button.type = 'button';
      button.title = chat.title;
      if (chat === current) button.setAttribute('aria-current', 'true');
      button.onclick = () => {
        if (pending) return;
        current = chat;
        status();
        renderChat();
      };
      row.append(button);
      return row;
    }));
  }

  function displayText(container, text) {
    container.replaceChildren();
    let offset = 0;
    // User and model content remain plain DOM text, including any HTML within a code fence.
    for (const match of text.matchAll(/```[^\n`]*\n([\s\S]*?)```/g)) {
      container.append(document.createTextNode(text.slice(offset, match.index)));
      const pre = element('pre');
      pre.append(element('code', match[1].replace(/\n$/, '')));
      container.append(pre);
      offset = match.index + match[0].length;
    }
    container.append(document.createTextNode(text.slice(offset)));
  }

  function messageNode(message, streaming = false) {
    const article = element('article', '', 'chat-message chat-message-' + message.role);
    const content = element('div', '', 'chat-content');
    if (streaming) content.textContent = message.content;
    else displayText(content, message.content);
    article.append(element('header', message.role === 'user' ? t('You') : message.model), content);
    if (message.role === 'assistant' && !streaming && message.content) {
      const copy = element('button', t('Copy'));
      copy.type = 'button';
      copy.dataset.copy = '';
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(message.content); status('Reply copied.'); }
        catch { status('Could not copy the reply.', true); }
      };
      article.append(copy);
    }
    return article;
  }

  function renderChat() {
    renderHistory();
    get('messages').replaceChildren(...(current?.messages || []).map(message => messageNode(message)));
    const hasMessages = Boolean(current?.messages.length);
    get('messages').hidden = !hasMessages;
    get('empty').hidden = hasMessages;
    renderSuggestions();
    controls();
    scrollDown();
  }

  function turnContext(pick, messages) {
    if (pick.mode !== 'chat') return [messages.at(-1)];
    const limit = effort() === 'high' ? 32000 : 18000;
    const encoder = new TextEncoder();
    const picked = [];
    let bytes = 0;
    for (const entry of messages.slice(-23).reverse()) {
      if (!entry.content) continue;
      bytes += encoder.encode(JSON.stringify(entry)).length;
      if (picked.length && bytes > limit) break;
      picked.unshift(entry);
    }
    if (picked[0]?.role === 'assistant') picked.shift();
    return picked;
  }

  async function readStream(response, handle) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    try {
      while (true) {
        const { value, done } = await reader.read();
        buffer += decoder.decode(value, { stream: !done });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines) if (line.trim()) handle(JSON.parse(line));
        if (done) {
          if (buffer.trim()) handle(JSON.parse(buffer));
          break;
        }
      }
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  async function send() {
    const pick = model();
    const text = get('input').value.trim();
    if (pending || !pick?.ready || !text) return;
    const selectedEffort = effort();
    if (!current) current = { title: '', messages: [] };
    const chat = current;
    if (!chat.title) {
      chat.title = text.replace(/\s+/g, ' ').slice(0, 70);
      chats = [chat, ...chats].slice(0, 30);
    }
    chat.messages.push({ role: 'user', content: text });
    const messages = turnContext(pick, chat.messages.map(({ role, content }) => ({ role, content })));
    const reply = { role: 'assistant', content: '', model: pick.label };
    chat.messages.push(reply);
    get('input').value = '';
    const controller = new AbortController();
    pending = controller;
    renderChat();
    const streamingNode = messageNode(reply, true);
    get('messages').lastElementChild.replaceWith(streamingNode);
    const textNode = document.createTextNode('');
    streamingNode.querySelector('.chat-content').append(textNode);
    status('Preparing reply…');
    let completed = false;
    try {
      const response = await request('/api/chat/response', { model: pick.id, effort: selectedEffort, messages }, controller.signal);
      await readStream(response, event => {
        if (event.error) throw new Error(event.error);
        if (event.status) status(event.status);
        if (typeof event.delta === 'string' && event.delta) {
          const view = get('scroll');
          const nearBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 110;
          reply.content += event.delta;
          textNode.appendData(event.delta);
          status();
          if (nearBottom) scrollDown();
        }
        if (event.done) completed = true;
      });
      if (!completed || !reply.content.trim()) throw new Error('The model did not finish its reply. You can resend the message.');
      status('Reply complete.');
    } catch (error) {
      if (error.name === 'AbortError') status('Reply stopped.');
      else status(error.message || 'Could not reach the local model.', true);
      if (!reply.content) chat.messages.pop();
    } finally {
      pending = null;
      if (unlocked) renderChat();
    }
  }

  const modelLabel = item => item.ready ? item.label : `${item.label} · ${t('Preparing model')}`;

  function translate() {
    get('status').textContent = chatText(statusMessage);
    get('login-error').textContent = chatText(loginError);
    for (const [index, item] of catalog.entries()) {
      get('model').options[index].textContent = modelLabel(item);
    }
    get('messages').querySelectorAll('.chat-message-user header').forEach(node => { node.textContent = t('You'); });
    get('messages').querySelectorAll('[data-copy]').forEach(node => { node.textContent = t('Copy'); });
    renderSuggestions();
    controls();
  }

  async function refreshModels() {
    if (viewingCatalog || !unlocked || pending) return;
    viewingCatalog = true;
    try {
      const data = await (await request('/api/chat/models')).json();
      if (!unlocked || pending) return;
      const select = get('model');
      const previous = select.value;
      catalog = data.models;
      select.replaceChildren(...catalog.map(item => {
        const option = element('option', modelLabel(item));
        option.value = item.id;
        option.disabled = !item.ready;
        option.title = item.id;
        return option;
      }));
      const ready = catalog.filter(item => item.ready);
      if (ready.length) select.value = ready.some(item => item.id === previous) ? previous : ready[0].id;
      if (!data.ollama_online) status('Ollama is offline. Check the Studio launcher.', true);
      else status();
      renderChat();
    } catch (error) {
      if (unlocked) status(error.message, true);
    } finally {
      viewingCatalog = false;
    }
  }

  get('new').onclick = newChat;
  get('stop').onclick = () => pending?.abort();
  get('model').onchange = () => { renderSuggestions(); controls(); };
  get('input').oninput = controls;
  get('input').onkeydown = event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      send();
    }
  };
  document.querySelectorAll('[name="chat-effort"]').forEach(input => { input.onchange = controls; });
  get('composer').onsubmit = event => { event.preventDefault(); send(); };
  get('login').onsubmit = async event => {
    event.preventDefault();
    const errorNode = get('login-error');
    errorNode.hidden = true;
    try { await unlock(get('key').value); }
    catch (error) {
      loginError = error.message;
      errorNode.textContent = chatText(loginError);
      errorNode.hidden = false;
    }
    finally { get('key').value = ''; }
  };

  return {
    translate,
    sync(isActive, isUnlocked) {
      const refresh = isActive && isUnlocked && (!active || !unlocked);
      if (!isUnlocked && unlocked) {
        pending?.abort();
        chats = [];
        current = undefined;
        catalog = [];
        get('model').replaceChildren(element('option', t('Loading models…')));
        get('input').value = '';
        get('messages').replaceChildren();
        get('history').replaceChildren();
      }
      active = isActive;
      unlocked = isUnlocked;
      get('lock').hidden = isUnlocked;
      get('shell').hidden = !isUnlocked;
      if (refresh) refreshModels();
    },
  };
};
