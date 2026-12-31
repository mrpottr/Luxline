import React, { useEffect, useRef, useState } from 'react';
import './MarketplaceChatbot.css';

const NEXORA_LOGO_SRC = './image_directory/nexora-ai.jpg';

function getOrCreateSessionId() {
  const key = 'luxline_nexora_session_id';
  let id = localStorage.getItem(key);
  if (!id) {
    id = globalThis.crypto?.randomUUID?.() || `nexora-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    localStorage.setItem(key, id);
  }
  return id;
}

function formatMoney(amount, currency) {
  if (amount == null || Number.isNaN(Number(amount))) return '—';
  try {
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency: currency || 'LKR',
      maximumFractionDigits: 0,
    }).format(Number(amount));
  } catch {
    return `${currency || 'LKR'} ${Number(amount).toLocaleString()}`;
  }
}

function renderSimpleMarkdown(text) {
  if (!text) return null;
  return text.split('\n').map((line, idx) => {
    const formatted = line.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`(.+?)`/g, '<code>$1</code>');
    return <p key={idx} className="nexora-md-line" dangerouslySetInnerHTML={{ __html: formatted || '&nbsp;' }} />;
  });
}

function badgeClass(badge) {
  if (badge === 'Undervalued') return 'nexora-badge undervalued';
  if (badge === 'Above Market Average') return 'nexora-badge over';
  if (badge === 'Fair Market Value') return 'nexora-badge fair';
  return 'nexora-badge';
}

export default function MarketplaceChatbot({ apiBase, externalPrompt = null, onExternalPromptHandled }) {
  const [isOpen, setIsOpen] = useState(false);
  const [logoFailed, setLogoFailed] = useState(false);
  const [sessionId] = useState(getOrCreateSessionId);
  const [currency, setCurrency] = useState('LKR');
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [messages, setMessages] = useState([
    {
      role: 'assistant',
      content:
        "Hello, I'm **Nexora**, your AI Marketplace Concierge. Ask me to find cars, properties, or watches, recommend the best areas for your budget, or check if a listing is fairly priced.",
      listings: [],
      market_stats: {},
      suggested_followups: [
        'Best areas for a 3-bed house under 35M LKR',
        'Show Porsche 911 or luxury SUVs',
        'Compare Rolex market prices',
      ],
    },
  ]);

  const scrollRef = useRef(null);

  useEffect(() => {
    if (!isOpen) return;
    fetch(`${apiBase}/chat/${encodeURIComponent(sessionId)}/history`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data?.messages?.length) {
          setMessages(data.messages);
        }
      })
      .catch(() => {});
  }, [apiBase, isOpen, sessionId]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages, loading, isOpen]);

  useEffect(() => {
    if (externalPrompt && externalPrompt.trim()) {
      setIsOpen(true);
      sendMessage(externalPrompt.trim());
      if (onExternalPromptHandled) onExternalPromptHandled();
    }
  }, [externalPrompt]);

  async function sendMessage(textToSend) {
    const trimmed = (textToSend ?? input).trim();
    if (!trimmed || loading) return;

    setInput('');
    setMessages((prev) => [...prev, { role: 'user', content: trimmed }]);
    setLoading(true);

    try {
      const response = await fetch(`${apiBase}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          message: trimmed,
          currency,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.detail || 'Nexora could not complete this request.');
      }

      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: data.assistant_message,
          listings: data.listings || [],
          market_stats: data.market_stats || {},
          suggested_followups: data.suggested_followups || [],
        },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: `**Notice:** ${err.message || 'Unable to reach Nexora right now.'}`,
          listings: [],
          market_stats: {},
          suggested_followups: [],
        },
      ]);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="nexora-root">
      {isOpen && (
        <section className="nexora-drawer" aria-label="Nexora AI Concierge">
          <header className="nexora-header">
            <div className="nexora-identity">
              {!logoFailed ? (
                <img
                  src={NEXORA_LOGO_SRC}
                  alt="Nexora AI"
                  className="nexora-avatar"
                  onError={() => setLogoFailed(true)}
                />
              ) : (
                <span className="nexora-avatar-fallback">N</span>
              )}
              <div>
                <div className="nexora-title">Nexora</div>
                <div className="nexora-subtitle">AI Marketplace Concierge</div>
              </div>
            </div>

            <div className="nexora-header-actions">
              <select
                aria-label="Preferred currency"
                className="nexora-currency-select"
                value={currency}
                onChange={(e) => setCurrency(e.target.value)}
              >
                <option value="LKR">LKR</option>
                <option value="USD">USD</option>
                <option value="GBP">GBP</option>
                <option value="EUR">EUR</option>
              </select>
              <button
                type="button"
                className="nexora-close-btn"
                aria-label="Close Nexora chat"
                onClick={() => setIsOpen(false)}
              >
                ×
              </button>
            </div>
          </header>

          <div className="nexora-messages" ref={scrollRef}>
            {messages.map((msg, idx) => (
              <div key={idx} className={`nexora-msg nexora-msg-${msg.role}`}>
                <div className="nexora-bubble">{renderSimpleMarkdown(msg.content)}</div>

                {msg.role === 'assistant' && msg.market_stats && (msg.market_stats.sample_size > 0 || msg.market_stats.median_price) && (
                  <div className="nexora-stats-pill">
                    {msg.market_stats.median_price != null && (
                      <span>Median: {formatMoney(msg.market_stats.median_price, msg.market_stats.currency || currency)}</span>
                    )}
                    <span>{msg.market_stats.total_matches ?? msg.market_stats.sample_size} Matches</span>
                    {msg.market_stats.is_low_sample && <span className="nexora-low-sample">Low Sample</span>}
                  </div>
                )}

                {msg.role === 'assistant' && msg.listings?.length > 0 && (
                  <div className="nexora-cards-strip">
                    {msg.listings.map((item) => (
                      <a key={item.id} href={item.listing_url} className="nexora-listing-card">
                        <div className="nexora-card-img-wrap">
                          {item.thumbnail_url ? (
                            <img src={item.thumbnail_url} alt={item.title} className="nexora-card-img" />
                          ) : (
                            <div className="nexora-card-img-placeholder">{item.category}</div>
                          )}
                          {item.valuation_badge && (
                            <span className={badgeClass(item.valuation_badge)}>{item.valuation_badge}</span>
                          )}
                        </div>
                        <div className="nexora-card-body">
                          <div className="nexora-card-price">{formatMoney(item.price, item.currency)}</div>
                          <div className="nexora-card-title">{item.title}</div>
                          <div className="nexora-card-loc">{item.location}</div>
                          <div className="nexora-card-specs">
                            {Object.entries(item.key_specs || {})
                              .slice(0, 3)
                              .map(([k, v]) => `${v} ${k.replace('_', ' ')}`)
                              .join(' · ')}
                          </div>
                        </div>
                      </a>
                    ))}
                  </div>
                )}

                {msg.role === 'assistant' && msg.suggested_followups?.length > 0 && idx === messages.length - 1 && (
                  <div className="nexora-followups">
                    {msg.suggested_followups.map((chip) => (
                      <button
                        key={chip}
                        type="button"
                        className="nexora-chip"
                        onClick={() => sendMessage(chip)}
                      >
                        {chip}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}

            {loading && (
              <div className="nexora-msg nexora-msg-assistant">
                <div className="nexora-skeleton">
                  <div className="nexora-skeleton-line" />
                  <div className="nexora-skeleton-line short" />
                </div>
              </div>
            )}
          </div>

          <form
            className="nexora-input-bar"
            onSubmit={(e) => {
              e.preventDefault();
              sendMessage();
            }}
          >
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask Nexora about cars, houses, watches..."
              aria-label="Message Nexora"
            />
            <button type="submit" disabled={loading || !input.trim()}>
              Send
            </button>
          </form>
        </section>
      )}

      <button
        type="button"
        className="nexora-launcher"
        aria-label="Open Nexora AI Concierge"
        title="Ask Nexora AI"
        onClick={() => setIsOpen((prev) => !prev)}
      >
        {!logoFailed ? (
          <img
            src={NEXORA_LOGO_SRC}
            alt="Nexora AI"
            className="nexora-launcher-img"
            onError={() => setLogoFailed(true)}
          />
        ) : (
          <span className="nexora-launcher-fallback">N</span>
        )}
        <span className="nexora-online-dot" />
      </button>
    </div>
  );
}
