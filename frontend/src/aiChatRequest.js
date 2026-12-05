import { sendChatMessage } from './api.js';

export const emptyChat = () => ({ messages: [], threadId: null, status: 'idle', error: '', needsNew: false });

// Owns admission synchronously, before React renders disabled controls.
export function createChatRequest(send = sendChatMessage) {
  let active = null;
  let generation = 0;
  let state = emptyChat();
  const cancel = () => { generation++; active?.abort(); active = null; };
  return {
    cancel,
    reset(onState) { cancel(); state = emptyChat(); onState?.(state); },
    async start({ message, password, pending = false, onState, onUnauthorized, onActions, onRecover, isCurrent = () => true }) {
      if (!password || pending || active || state.needsNew || typeof message !== 'string' ||
          !message.trim() || [...message].length > 4000 || !isCurrent()) return false;
      const controller = new AbortController();
      const identity = generation;
      active = controller;
      const current = () => active === controller && generation === identity && !controller.signal.aborted && isCurrent();
      const messages = [...state.messages, { role: 'user', text: message }].slice(-40);
      state = { ...state, messages, status: 'loading', error: '' };
      onState(state);
      try {
        const data = await send(message, state.threadId, password, controller.signal);
        if (!current()) return false;
        state = { messages: [...messages, { role: 'assistant', text: data.answer }].slice(-40),
          threadId: data.thread_id, status: 'ready', error: '', needsNew: false };
        onState(state);
        onActions?.(data.actions);
      } catch (error) {
        if (!current()) return false;
        state = { ...state, status: 'error', error: error.message, needsNew: Boolean(error.requiresNewDialogue) };
        onState(state);
        if (error.status === 401) onUnauthorized?.();
        else onRecover?.();
      } finally {
        if (active === controller) active = null;
      }
      return true;
    },
  };
}
