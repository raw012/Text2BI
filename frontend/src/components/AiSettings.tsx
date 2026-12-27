import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { AiSettingsState } from "../lib/api";

/** Choose an AI service and model with your own key. The key is sent once and never shown again. */
export function AiSettings() {
  const [state, setState] = useState<AiSettingsState | null>(null);
  const [provider, setProvider] = useState("openai");
  const [key, setKey] = useState("");
  const [models, setModels] = useState<string[] | null>(null);
  const [model, setModel] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);

  useEffect(() => {
    api.aiSettings().then(setState).catch((caught) => setMessage({ text: caught.message, bad: true }));
  }, []);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setMessage(null);
    try {
      await action();
    } catch (caught) {
      setMessage({ text: caught instanceof Error ? caught.message : "Something went wrong.", bad: true });
    } finally {
      setBusy(false);
    }
  }

  const check = () => run(async () => {
    const found = (await api.aiModels(provider, key)).models;
    setModels(found);
    setModel("");
    if (!found.length) setMessage({ text: "This service didn't return a model list. Type the model name." });
  });
  const save = () => run(async () => {
    setState(await api.saveAiKey(provider, key, model));
    setKey("");
    setModels(null);
    setMessage({ text: "Saved. New dashboards will use your key." });
  });
  const remove = () => run(async () => {
    setState(await api.removeAiKey());
    setMessage({ text: "Your key was deleted." });
  });

  if (!state) return <div className="ai-settings">{message && <p role="alert" className="sign-in-error">{message.text}</p>}</div>;
  const own = state.own && (state.providers.find((item) => item.id === state.own?.provider)?.name || state.own.provider);
  return (
    <div className="ai-settings">
      <h1>AI settings</h1>
      <section>
        <h2>In use now</h2>
        {state.own
          ? <><p><b>Your key</b>: {own}, {state.own.model}</p><button type="button" className="secondary-button" onClick={() => void remove()} disabled={busy}>Delete my key</button></>
          : <p>{state.shared_available ? "The site's free AI allowance, shared by all visitors each day." : "No AI is available right now. Dashboards are built with fixed rules until you add a key."}</p>}
      </section>
      <section>
        <h2>{state.own ? "Change key" : "Use your own key"}</h2>
        <label>AI service<select value={provider} onChange={(event) => { setProvider(event.target.value); setModels(null); }}>{state.providers.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label>API key<input type="password" autoComplete="off" spellCheck={false} value={key} onChange={(event) => { setKey(event.target.value); setModels(null); }} /></label>
        {!models && <button type="button" className="dark-button" onClick={() => void check()} disabled={busy || key.trim().length < 8}>{busy ? "Checking…" : "Check key"}</button>}
        {models && <>
          <label>Model<input list="ai-models" value={model} placeholder={models.length ? `Search ${models.length} models` : "Model name"} onChange={(event) => setModel(event.target.value)} /></label>
          <datalist id="ai-models">{models.map((item) => <option key={item} value={item} />)}</datalist>
          <button type="button" className="dark-button" onClick={() => void save()} disabled={busy || !model.trim()}>Save</button>
        </>}
        <p>Your key is stored encrypted, sent only to the service you choose, and never shown again. Use a key with a spending limit. Your request, column names and summary figures, which can include values from your data, go to that service.</p>
      </section>
      {message && <p role="status" className={message.bad ? "sign-in-error" : ""}>{message.text}</p>}
    </div>
  );
}
