/**
 * Local IndexedDB storage for heavy course PDFs and study notes ($0.00 AWS cost — Rule 9).
 */

const DB_NAME = 'memora_sanctuary_docs';
const DB_VERSION = 1;
const STORE_NAME = 'documents';

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        const store = db.createObjectStore(STORE_NAME, { keyPath: 'id' });
        store.createIndex('folderId', 'folderId', { unique: false });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('Impossible ouvrir IndexedDB.'));
  });
}

export const documentsDb = {
  async listDocuments() {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readonly');
      const req = tx.objectStore(STORE_NAME).getAll();
      req.onsuccess = () => {
        const docs = (req.result || []).sort((a, b) => (b.createdAt || '').localeCompare(a.createdAt || ''));
        resolve(docs);
      };
      req.onerror = () => reject(req.error);
    });
  },

  async saveDocument(doc) {
    const db = await openDb();
    const record = {
      id: doc.id || `doc_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
      title: doc.title,
      kind: doc.kind || 'pdf', // 'pdf' | 'note'
      folderId: doc.folderId || null,
      size: doc.size || 0,
      pageCount: doc.pageCount || 1,
      extractedText: doc.extractedText || '',
      pdfBytes: doc.pdfBytes || null, // ArrayBuffer for PDFs
      summary: doc.summary || null,
      createdAt: doc.createdAt || new Date().toISOString(),
    };

    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      tx.objectStore(STORE_NAME).put(record);
      tx.oncomplete = () => resolve(record);
      tx.onerror = () => reject(tx.error);
    });
  },

  async updateDocument(id, patch) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      const store = tx.objectStore(STORE_NAME);
      const getReq = store.get(id);
      getReq.onsuccess = () => {
        const current = getReq.result;
        if (!current) {
          resolve(null);
          return;
        }
        const updated = { ...current, ...patch };
        store.put(updated);
        tx.oncomplete = () => resolve(updated);
      };
      getReq.onerror = () => reject(getReq.error);
    });
  },

  async deleteDocument(id) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      tx.objectStore(STORE_NAME).delete(id);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => reject(tx.error);
    });
  },
};
