"""The preview is always a CSP sandbox with an opaque origin and volatile storage."""

import re

CSP = (
    "sandbox allow-scripts allow-forms; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)
MEMORY = """<script>
(() => {
  const rows=new Map();let next=1;
  window.fetch=async (path, opts={})=>{
    const url=new URL(typeof path==='string'?path:path.url,location.href);
    const match=url.pathname.match(/^\\/api\\/records(?:\\/(\\d+))?$/);
    if(!match)return Response.json({}, {status:404});
    const id=Number(match[1]);
    const method=(opts.method||'GET').toUpperCase();
    if(method==='GET'&&!id)return Response.json([...rows.values()]);
    if(method==='POST'&&!id){
      const row={...JSON.parse(opts.body),id:next++};rows.set(row.id,row);
      return Response.json(row,{status:201});
    }
    if(!rows.has(id))return Response.json({}, {status:404});
    if(method==='DELETE'){rows.delete(id);return Response.json({id});}
    if(method==='PATCH'){
      const row={...rows.get(id),...JSON.parse(opts.body),id};rows.set(id,row);return Response.json(row);
    }
    return Response.json({}, {status:405});
  };
})();
</script>"""


FORM_GUARD = """<script>
// Records are saved through fetch. Avoid a second, native form navigation.
window.addEventListener('submit', event => event.preventDefault());
</script>"""


def app_document(html):
    """Use identical submit behavior for previews and downloaded SQLite apps."""
    if FORM_GUARD in html:
        return html
    # Preserve the doctype and the original event handlers. Listening on window
    # allows the form's own handlers and browser validation to run first.
    end = re.search(r"(?:</body\s*>\s*)?(?:</html\s*>\s*)?\Z", html, re.IGNORECASE)
    at = end.start()
    return html[:at] + FORM_GUARD + html[at:]


def render(mode, files):
    html = files["index.html"]
    if mode == "app":
        return "<!doctype html>" + MEMORY + app_document(html)
    return html
