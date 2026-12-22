import { useState } from 'react';
import { identityApi } from './cloudIdentity';

type Variety = { id: number; label: string; unit: string; price_paise: number; stock_quantity: number | null; is_available: boolean };
type Product = { id: number; name: string; description?: string | null; category_id?: number | null; varieties: Variety[] };
type Category = { id: number; name: string };
type Props = { shopId: number; products: Product[]; categories: Category[]; reload: () => Promise<void>; notify: (message: string) => void };

function ProductEditor({ shopId, product, categories, reload, notify }: Omit<Props, 'products'> & { product: Product }) {
  const [name, setName] = useState(product.name);
  const [description, setDescription] = useState(product.description || '');
  const [category, setCategory] = useState(product.category_id?.toString() || '');
  const [label, setLabel] = useState('');
  const [unit, setUnit] = useState('each');
  const [price, setPrice] = useState('');
  const [stock, setStock] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const path = `/api/shops/${shopId}/products/${product.id}`;
  async function change(url: string, method: string, body: object | undefined, message: string) {
    setBusy(true); setError('');
    try {
      await identityApi(url, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
      await reload(); notify(message); return true;
    } catch (e: any) { setError(e.message); return false; }
    finally { setBusy(false); }
  }
  async function saveProduct(e: React.FormEvent) {
    e.preventDefault();
    await change(path, 'PATCH', { name, description, category_id: category ? Number(category) : null }, 'Product updated');
  }
  async function addVariety(e: React.FormEvent) {
    e.preventDefault();
    const paise = Math.round(Number(price) * 100);
    const quantity = stock === '' ? null : Number(stock);
    if (!Number.isSafeInteger(paise) || paise <= 0 || (quantity !== null && (!Number.isSafeInteger(quantity) || quantity < 0))) {
      setError('Enter a valid price and stock quantity.'); return;
    }
    if (await change(`${path}/varieties`, 'POST', { label, unit, price_paise: paise, stock_quantity: quantity }, 'Variety added')) {
      setLabel(''); setPrice(''); setStock('');
    }
  }
  return <details className="shop-form">
    <summary>{product.name}</summary>
    {error && <p className="error-banner">{error}</p>}
    <form className="shop-form" onSubmit={saveProduct}>
      <label>Product name<input required maxLength={120} value={name} onChange={e => setName(e.target.value)}/></label>
      <label>Description<textarea maxLength={500} value={description} onChange={e => setDescription(e.target.value)}/></label>
      <label>Category<select value={category} onChange={e => setCategory(e.target.value)}><option value="">No category</option>
        {categories.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
      <button className="btn secondary" disabled={busy}>Save product</button>
    </form>
    {product.varieties.map(v => <div className="shop-row" key={v.id}>
      <b>{v.label} · {v.unit}</b>
      <button className="text-btn" disabled={busy} onClick={() => change(`${path}/varieties/${v.id}`, 'PATCH', { is_available: !v.is_available }, 'Variety updated')}>{v.is_available ? 'Mark unavailable' : 'Make available'}</button>
      <button className="text-btn" disabled={busy} onClick={() => {
        if (window.confirm('Remove this variety from the catalog? Past bills will retain it.')) void change(`${path}/varieties/${v.id}/archive`, 'POST', undefined, 'Variety removed');
      }}>Remove variety</button>
    </div>)}
    <form className="shop-form" onSubmit={addVariety}>
      <h3>Add another variety</h3>
      <label>Label<input required maxLength={80} value={label} onChange={e => setLabel(e.target.value)}/></label>
      <label>Unit<input required maxLength={24} value={unit} onChange={e => setUnit(e.target.value)}/></label>
      <label>Price (₹)<input required type="number" min="0.01" step="0.01" value={price} onChange={e => setPrice(e.target.value)}/></label>
      <label>Stock (blank for untracked)<input type="number" min="0" step="1" value={stock} onChange={e => setStock(e.target.value)}/></label>
      <button className="btn secondary" disabled={busy}>Add variety</button>
    </form>
  </details>;
}

export default function CatalogTools(props: Props) {
  return <section className="panel settings-card">
    <h2>Edit catalog</h2>
    {!props.products.length && <p>Add a product first to edit its details and varieties.</p>}
    {props.products.map(p => <ProductEditor key={p.id} {...props} product={p}/>)}
  </section>;
}
