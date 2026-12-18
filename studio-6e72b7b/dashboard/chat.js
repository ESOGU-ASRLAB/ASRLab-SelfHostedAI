'use strict';

window.createStudioChat = ({ request, unlock }) => {
  const get = id => document.getElementById('chat-' + id);
  const labels = {
    chat: 'Bir mesaj yaz…',
    completion: 'Tamamlanacak metnin başlangıcını yaz…',
    translation: 'Hedef dili belirt ve çevrilecek metni ekle…',
  };
  const examples = {
    chat: [['Kodu açıkla', 'Bu kodu adım adım açıkla.\n\n'],
      ['Metni özetle', 'Aşağıdaki metni üç maddede özetle.\n\n'],
      ['Plan çıkar', 'Aşağıdaki hedef için uygulanabilir bir plan hazırla.\n\n']],
    completion: [['Türkçe paragraf', 'Anadolu’da baharın ilk günlerinde'],
      ['Kod tamamlama', 'Python’da bir liste oluşturmak için köşeli parantez kullanılır. Örnek\n\n']],
    translation: [['Türkçeye çevir', 'Aşağıdaki metni Türkçeye çevir.\n\n'],
      ['İngilizceye çevir', 'Aşağıdaki metni İngilizceye çevir.\n\n']],
  };
  let catalog = [];
  let chats = [];
  let current;
  let active = false;
  let unlocked = false;
  let viewingCatalog = false;
  let pending = null;

  const model = () => catalog.find(item => item.id === get('model').value);
  const effort = () => document.querySelector('[name="chat-effort"]:checked').value;
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  };

  function status(message = '', error = false) {
    get('status').textContent = message;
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
    get('input').placeholder = labels[pick?.mode || 'chat'];
    const high = effort() === 'high';
    get('profile-note').textContent = !pick?.ready ? '' : (pick.mode === 'chat'
      ? (high ? 'Daha geniş bağlam ve daha uzun yanıt.' : 'Daha kısa yanıt ve daha düşük bellek kullanımı.')
      : (high ? 'Daha uzun giriş ve çıktı.' : 'Daha kısa giriş ve çıktı.'));
  }

  function renderSuggestions() {
    const items = examples[model()?.mode || 'chat'];
    const buttons = items.map(([label, prompt]) => {
      const button = element('button', label);
      button.type = 'button';
      button.onclick = () => {
        get('input').value = prompt;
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
    article.append(element('header', message.role === 'user' ? 'Sen' : message.model), content);
    if (message.role === 'assistant' && !streaming && message.content) {
      const copy = element('button', 'Kopyala');
      copy.type = 'button';
      copy.dataset.copy = '';
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(message.content); status('Yanıt kopyalandı.'); }
        catch { status('Yanıt kopyalanamadı.', true); }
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
    status('Yanıt hazırlanıyor…');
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
      if (!completed || !reply.content.trim()) throw new Error('Model yanıtı tamamlamadı. Mesajı yeniden gönderebilirsin.');
      status('Yanıt tamamlandı.');
    } catch (error) {
      if (error.name === 'AbortError') status('Yanıt durduruldu.');
      else status(error.message || 'Yerel modele ulaşılamadı.', true);
      if (!reply.content) chat.messages.pop();
    } finally {
      pending = null;
      if (unlocked) renderChat();
    }
  }

  async function refreshModels() {
    if (viewingCatalog || !unlocked) return;
    viewingCatalog = true;
    try {
      const data = await (await request('/api/chat/models')).json();
      if (!unlocked) return;
      const select = get('model');
      const previous = select.value;
      catalog = data.models;
      select.replaceChildren(...catalog.map(item => {
        const option = element('option', item.label + (item.ready ? '' : ' · hazırlanıyor'));
        option.value = item.id;
        option.disabled = !item.ready;
        option.title = item.id;
        return option;
      }));
      const ready = catalog.filter(item => item.ready);
      if (ready.length) select.value = ready.some(item => item.id === previous) ? previous : ready[0].id;
      if (!data.ollama_online) status('Ollama bağlantısı yok. Studio başlatıcısını kontrol et.', true);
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
    catch (error) { errorNode.textContent = error.message; errorNode.hidden = false; }
    finally { get('key').value = ''; }
  };

  return {
    sync(isActive, isUnlocked) {
      const refresh = isActive && isUnlocked && (!active || !unlocked);
      if (!isUnlocked && unlocked) {
        pending?.abort();
        chats = [];
        current = undefined;
        catalog = [];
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
