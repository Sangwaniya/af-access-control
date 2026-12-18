import React, { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";

interface CameraItem {
  id: string;
  name: string;
  type: string;
  main_url: string;
  enabled: boolean;
}

export function CamerasPage(): React.ReactElement {
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [openAdd, setOpenAdd] = useState(false);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [testResult, setTestResult] = useState<string>("");

  const load = async (): Promise<void> => {
    try {
      const r = await fetch("/cameras");
      const d = (await r.json()) as { cameras?: CameraItem[] };
      setCameras(d.cameras ?? []);
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const testConn = async (): Promise<void> => {
    setTestResult("Testing connection...");
    try {
      const r = await fetch("/cameras/test", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-ANPR-Role": "admin" },
        body: JSON.stringify({ name: name || "Test", type: "rtsp", main_url: url }),
      });
      const d = (await r.json()) as unknown;
      setTestResult(JSON.stringify(d, null, 2));
    } catch (e) {
      setTestResult(String(e));
    }
  };

  const saveCamera = async (): Promise<void> => {
    if (!url.trim()) return;
    await fetch("/cameras", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-ANPR-Role": "admin" },
      body: JSON.stringify({ name: name || "Gate Camera", type: "rtsp", main_url: url.trim() }),
    });
    setOpenAdd(false);
    setName("");
    setUrl("");
    await load();
  };

  return (
    <section className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2>Cameras</h2>
        <button type="button" className="btn" onClick={() => setOpenAdd(true)}>
          Add Camera
        </button>
      </div>

      {cameras.length === 0 ? (
        <div className="muted">No cameras configured yet. Click Add Camera to connect an RTSP or webcam source.</div>
      ) : (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))", gap: 12 }}>
          {cameras.map((c) => (
            <div key={c.id} className="card" style={{ background: "var(--surface)" }}>
              <img
                src={`/cameras/${encodeURIComponent(c.id)}/snapshot`}
                alt={c.name}
                style={{ width: "100%", height: 150, objectFit: "cover", borderRadius: 6, background: "#000" }}
              />
              <div><b>{c.name}</b> ({c.type})</div>
              <div className="mono muted">{c.main_url}</div>
            </div>
          ))}
        </div>
      )}

      <Dialog.Root open={openAdd} onOpenChange={setOpenAdd}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            <Dialog.Title>Add Camera</Dialog.Title>
            <input placeholder="Camera name" value={name} onChange={(e) => setName(e.target.value)} />
            <input placeholder="rtsp://192.168.1.64:554/Streaming/Channels/101" value={url} onChange={(e) => setUrl(e.target.value)} />
            <div className="row">
              <button type="button" className="btn btn-sec" onClick={() => void testConn()}>
                Test Connection
              </button>
              <button type="button" className="btn" onClick={() => void saveCamera()}>
                Save Camera
              </button>
              <Dialog.Close asChild>
                <button type="button" className="btn btn-sec">Cancel</button>
              </Dialog.Close>
            </div>
            {testResult && <pre className="mono" style={{ fontSize: "0.78rem", whiteSpace: "pre-wrap" }}>{testResult}</pre>}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </section>
  );
}
