// One WebSocket to the room, reopened whenever it drops.

export function connect(role, onMessage) {
  let socket;
  let attempt = 0;

  function open() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    socket = new WebSocket(`${scheme}://${location.host}/ws?role=${role}`);
    socket.onopen = () => {
      attempt = 0;
    };
    socket.onmessage = (event) => onMessage(JSON.parse(event.data));
    socket.onclose = () => setTimeout(open, Math.min(4000, 250 * 2 ** attempt++));
  }

  open();
  return {
    send(message) {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
    },
  };
}

export function clock(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

export function keyName(semitones) {
  return semitones > 0 ? `+${semitones}` : semitones < 0 ? `−${-semitones}` : '0';
}

export function vocalName(level) {
  return level > 0 ? `${Math.round(level * 100)}%` : 'Off';
}
