"""Optional paired-phone connection; every UI operation stays on the Tk thread."""
from __future__ import annotations
import json
import threading
import uuid
import tkinter as tk
from tkinter import ttk, messagebox
import price_history
import price_tracking
from research_progress import ProgressUpdate


class DesktopCompanion:
    def __init__(self, ui):
        import companion_server
        import wishlist_app
        self.ui, self.engine = ui, wishlist_app
        self.service = self.pairing = self.active = None
        self.hub = companion_server.Hub(
            submit=lambda job: ui.bus.put(('phone_request', job)),
            history_list=lambda query: price_tracking.list_tracked(query=query),
            history_series=lambda key: [{**point, 'delivered_total': point.get('total')}
                                       for point in price_history.series(key)],
            history_remove=lambda key: price_tracking.remove_tracked([key]),
            tracking_status=price_tracking.inspect_status, version=wishlist_app.load_version())
        panel = ttk.Frame(ui.notebook, padding=18)
        ui.notebook.add(panel, text='iPhone')
        ttk.Label(panel, text='Your Wishlist, on iPhone', style='Title.TLabel').pack(anchor='w')
        ttk.Label(panel, text='Connect the SideStore companion to this computer. Keep this app open for phone research.\nDaily tracking and Telegram still run on Windows when the phone is closed.',
                  style='Sub.TLabel', wraplength=880).pack(anchor='w', pady=(8, 18))
        row = ttk.Frame(panel)
        row.pack(fill='x')
        ttk.Label(row, text='Computer’s private IPv4 address').pack(side='left')
        self.host = tk.StringVar(value='')
        ttk.Entry(row, textvariable=self.host, width=20).pack(side='left', padx=8)
        ttk.Button(row, text='Start iPhone connection', command=self.start, style='Accent.TButton').pack(side='left', padx=8)
        ttk.Button(row, text='Stop connection', command=self.stop).pack(side='left')
        self.status = tk.StringVar(value='Off · no phone connection is running.')
        ttk.Label(panel, textvariable=self.status, style='Sub.TLabel', wraplength=880).pack(anchor='w', pady=14)
        ttk.Label(panel, text='Pairing code · keep private').pack(anchor='w')
        self.code = tk.Text(panel, height=8, wrap='word', relief='flat', padx=12, pady=12, state='disabled')
        self.code.pack(fill='x', pady=8)
        ttk.Label(panel, text='Paste this code into Connect on your iPhone. It permits viewing History, starting research and price checks, and removing individual tracked products.\nUse the same trusted private network. No firewall exception, public tunnel or router change is created automatically.',
                  style='Sub.TLabel', wraplength=880).pack(anchor='w', pady=8)

    def _show_code(self, text):
        self.code.configure(state='normal')
        self.code.delete('1.0', 'end')
        self.code.insert('1.0', text)
        self.code.configure(state='disabled')

    def start(self):
        import companion_server
        if self.service is not None:
            return
        host = self.host.get().strip()
        try:
            # Validate before the confirmation and before creating any credentials.
            import ipaddress
            address = ipaddress.IPv4Address(host)
            networks = [ipaddress.IPv4Network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
            if not any(address in net for net in networks):
                raise ValueError
        except ValueError:
            messagebox.showwarning('Check computer address', 'Enter this computer’s private IPv4 address, such as 192.168.1.20.')
            return
        if not messagebox.askyesno('Allow your paired iPhone?', f'Start a secure connection on {host}:8765?\n\nAnyone holding the new pairing code can view your Wishlist History, start local research and price checks, and remove watched products. Use a trusted private network. Stop the connection here to revoke access.'):
            return
        try:
            folder = self.engine.config_path().parent / ('phone-pairing-' + uuid.uuid4().hex)
            folder.parent.mkdir(parents=True, exist_ok=True)
            pair = companion_server.new_pairing(host, folder)
            service = companion_server.Server(self.hub, pair['token'], pair['certfile'], pair['keyfile'], host=host, port=8765)
            service.start()
            self.service, self.pairing = service, pair
            self._show_code(json.dumps({key: pair[key] for key in ('url', 'token', 'certificate_sha256')}, indent=2))
            self.status.set(f'On · {pair["url"]} · pair in the iPhone app’s Connect tab.')
        except Exception:
            if self.service is not None:
                self.service.stop()
                self.service = None
            self._show_code('')
            self.status.set('Could not start. Check this computer’s address, port 8765 and private-network permissions.')

    def stop(self):
        service, self.service = self.service, None
        if service is not None:
            service.stop()
        self.pairing = None
        self._show_code('')
        self.status.set('Off · phone access stopped. Existing research can finish on this computer.')

    def _complete_research(self, error=False):
        self.ui.research_running = False
        self.ui.research_button.configure(state='normal')
        self.ui.research_progress.finish('iPhone research failed · check the Windows local-model settings.' if error else 'iPhone research finished · review the results and any warnings on your phone', state='error' if error else 'complete')

    def handle_event(self, item):
        kind, ui = item[0], self.ui
        if kind == 'phone_request':
            job = item[1]
            if ui.research_running or ui.test_running or getattr(ui, 'tracking_running', False):
                self.hub.finish(job['id'], error='busy')
                return True
            self.active = job
            self.hub.mark_running(job['id'])
            if job['kind'] == 'history':
                ui._start_tracking_job(force=True, mode="manual", quiet=True)
                if not getattr(ui, 'tracking_running', False):
                    self.hub.finish(job['id'], error='configuration')
                    self.active = None
                return True
            model = (ui.model_var.get().strip() if ui.research_method_var.get() == self.engine.MODE_LOCAL
                     else ui._provider_models.get(self.engine.MODE_LOCAL, ''))
            base = ui.local_base_url_var.get().strip()
            zipcode, tax, location = ui.zip_var.get().strip(), ui.tax_var.get().strip(), ui.location_var.get().strip()
            api_key = ui._provider_api_keys.get(self.engine.MODE_LOCAL, '')
            if ui.research_method_var.get() == self.engine.MODE_LOCAL:
                api_key = ui.api_key_var.get().strip()
            if not model or not base:
                self.hub.finish(job['id'], error='configuration')
                self.active = None
                return True
            context = dict(markdown=job['markdown'], zipcode=zipcode, tax_rate=tax)
            ui.research_running = True
            ui.research_button.configure(state='disabled')
            ui.research_progress.update('Preparing iPhone research…')
            def worker():
                try:
                    output = self.engine.run_local_research(api_key, model, base, zipcode, tax, location,
                        self.engine.DEFAULT_PIPELINE, job['markdown'],
                        progress=lambda event: ui.bus.put(('phone_progress', job['id'], event)))
                    warnings = self.engine.validate_markdown(job['markdown'], output)
                    ui.bus.put(('phone_done', job['id'], output, warnings, context))
                except Exception:
                    ui.bus.put(('phone_error', job['id']))
            threading.Thread(target=worker, daemon=True).start()
            return True
        if kind == 'phone_progress':
            self.hub.update_progress(item[1], item[2])
            ui.research_progress.update(item[2])
            return True
        if kind in {'phone_done', 'phone_error'}:
            self._complete_research(kind == 'phone_error')
            if kind == 'phone_done':
                _, job_id, output, warnings, context = item
                warnings = list(warnings)
                logger = getattr(ui, '_append_console', None)
                try:
                    saved = self.engine.record_history(output, context['markdown'], 'Local model', 'iPhone',
                        zipcode=context['zipcode'], tax_rate=context['tax_rate'])
                    if saved.get('error'):
                        warnings.append('Research finished, but shared History could not be saved. Review the Windows app.')
                        if callable(logger):
                            logger('History', 'iPhone research could not save History: ' + str(saved['error'])[:300])
                    elif saved.get('points') and callable(logger):
                        logger('History', f"iPhone research recorded {saved['points']} price point(s) for {saved.get('products', 0)} product(s).")
                    ui.refresh_history()
                except Exception:
                    warnings.append('Research finished, but shared History could not be refreshed. Review the Windows app.')
                    if callable(logger):
                        logger('History', 'iPhone research finished, but shared History could not be refreshed.')
                self.hub.finish(job_id, output=output, warnings=warnings)
            else:
                self.hub.finish(item[1], error='research')
            self.active = None
            return True
        if self.active and self.active['kind'] == 'history':
            job_id = self.active['id']
            if kind == 'tracking_progress':
                self.hub.update_progress(job_id, item[1])
            elif kind in {'tracking_done', 'tracking_error'}:
                error = kind == 'tracking_error' or item[1].get('state') == 'error'
                self.hub.finish(job_id, summary=item[1] if kind == 'tracking_done' else None, error='tracking' if error else None)
                self.active = None
        return False
