project('evolution-mcp-plugin', 'c', version: '0.3.0', meson_version: '>=0.60')

shell = dependency('evolution-shell-3.0')
webkit = dependency('webkit2gtk-4.1')
# e-util/e-util.h pulls in the address book and calendar headers.
eds = [dependency('libebook-1.2'), dependency('libecal-2.0')]

# Evolution 3.55.1 replaced GtkUIManager with its own EUIManager.
use_eui = shell.version().version_compare('>=3.55')

privlibdir = shell.get_variable(pkgconfig: 'privlibdir')
plugindir = get_option('plugindir') != '' ? get_option('plugindir') : privlibdir / 'plugins'

shared_module('org-gnome-evolution-mcp',
  'evolution-mcp-plugin.c',
  dependencies: [shell, webkit] + eds,
  c_args: ['-DEMCP_EUI=@0@'.format(use_eui ? 1 : 0), '-DG_LOG_DOMAIN="evolution-mcp"', '-Wno-deprecated-declarations'],
  name_prefix: 'lib',
  install: true,
  install_dir: plugindir,
  install_rpath: privlibdir,
)

ui_352 = '''
      <ui-manager id="org.gnome.evolution.mail" callback="evolution_mcp_mail_shell_view_init">
        <menubar name="main-menu">
          <placeholder name="custom-menus">
            <menu action="evolution-mcp-menu">
              <menuitem action="evolution-mcp-run"/>
              <menuitem action="evolution-mcp-open"/>
              <separator/>
              <menuitem action="evolution-mcp-ai"/>
              <menuitem action="evolution-mcp-settings"/>
            </menu>
          </placeholder>
        </menubar>
      </ui-manager>'''
ui_eui = '''
      <ui-manager id="org.gnome.evolution.mail" callback="evolution_mcp_mail_shell_view_init"/>'''

eplug = configuration_data()
eplug.set('PLUGINDIR', plugindir)
eplug.set('UI', use_eui ? ui_eui : ui_352)
configure_file(
  input: 'org-gnome-evolution-mcp.eplug.in',
  output: 'org-gnome-evolution-mcp.eplug',
  configuration: eplug,
  install: true,
  install_dir: plugindir,
)

summary({'Evolution': shell.version(), 'EUIManager': use_eui, 'plugindir': plugindir})
