/*
 * Evolution plugin for evolution-mcp: adds a "Mejlassistent" menu to the
 * mail view. The menu opens the evolution-mcp admin page (accounts, choice of
 * AI, priorities, rules, triage runs) in a window inside Evolution.
 *
 * The page is served by `evolution-mcp admin --embedded`, which this plugin
 * starts on first use. The server listens on 127.0.0.1 with a random token and
 * exits when Evolution closes its stdin, i.e. when Evolution exits.
 *
 * Builds against Evolution 3.52 (GtkUIManager) and 3.56 or later (EUIManager).
 */

#include <string.h>

#include <glib/gi18n.h>
#include <gtk/gtk.h>
#include <webkit2/webkit2.h>

#include <e-util/e-util.h>
#include <shell/e-shell-view.h>
#include <shell/e-shell-window.h>

gint e_plugin_lib_enable (EPlugin *ep, gint enable);

typedef struct {
	GSubprocess *proc;
	GOutputStream *stdin_pipe;
	gchar *url;
	GtkWidget *window;
	WebKitWebView *view;
	GtkWindow *parent;
	gchar *pending_fragment;
	gboolean starting;
} McpState;

static McpState state;

static gchar *
find_evolution_mcp (void)
{
	const gchar *env = g_getenv ("EVOLUTION_MCP_BIN");
	gchar *path;

	if (env && *env && g_file_test (env, G_FILE_TEST_IS_EXECUTABLE))
		return g_strdup (env);

	path = g_find_program_in_path ("evolution-mcp");
	if (path)
		return path;

	/* `uv tool install` and `pipx` put it here, which is often not on
	 * the PATH of an app started from the desktop. */
	path = g_build_filename (g_get_home_dir (), ".local", "bin", "evolution-mcp", NULL);
	if (g_file_test (path, G_FILE_TEST_IS_EXECUTABLE))
		return path;
	g_free (path);

	return NULL;
}

static void
show_error (const gchar *primary, const gchar *secondary)
{
	GtkWidget *dialog;

	dialog = gtk_message_dialog_new (
		state.parent, GTK_DIALOG_DESTROY_WITH_PARENT,
		GTK_MESSAGE_ERROR, GTK_BUTTONS_CLOSE, "%s", primary);
	if (secondary)
		gtk_message_dialog_format_secondary_text (GTK_MESSAGE_DIALOG (dialog), "%s", secondary);
	g_signal_connect (dialog, "response", G_CALLBACK (gtk_widget_destroy), NULL);
	gtk_widget_show (dialog);
}

static void
load_fragment (const gchar *fragment)
{
	gchar *uri;

	uri = g_strconcat (state.url, "#", fragment ? fragment : "", NULL);
	webkit_web_view_load_uri (state.view, uri);
	g_free (uri);
}

static void
window_destroyed_cb (GtkWidget *widget, gpointer user_data)
{
	state.window = NULL;
	state.view = NULL;
}

static void
present_window (const gchar *fragment)
{
	if (!state.window) {
		GtkWidget *view;

		state.window = gtk_window_new (GTK_WINDOW_TOPLEVEL);
		gtk_window_set_title (GTK_WINDOW (state.window), "Mejlassistent");
		gtk_window_set_default_size (GTK_WINDOW (state.window), 1100, 800);
		gtk_window_set_icon_name (GTK_WINDOW (state.window), "mail-unread");
		if (state.parent)
			gtk_window_set_transient_for (GTK_WINDOW (state.window), state.parent);

		view = webkit_web_view_new ();
		state.view = WEBKIT_WEB_VIEW (view);
		gtk_container_add (GTK_CONTAINER (state.window), view);
		g_signal_connect (state.window, "destroy", G_CALLBACK (window_destroyed_cb), NULL);
		gtk_widget_show_all (state.window);
	}

	load_fragment (fragment);
	gtk_window_present (GTK_WINDOW (state.window));
}

static void
server_exited_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
	g_subprocess_wait_finish (G_SUBPROCESS (source), result, NULL);
	if (state.proc == G_SUBPROCESS (source)) {
		g_clear_object (&state.proc);
		g_clear_object (&state.stdin_pipe);
		g_clear_pointer (&state.url, g_free);
		if (state.window)
			gtk_widget_destroy (state.window);
	}
}

static void
read_line_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
	GDataInputStream *stream = G_DATA_INPUT_STREAM (source);
	GError *error = NULL;
	gchar *line;

	line = g_data_input_stream_read_line_finish_utf8 (stream, result, NULL, &error);
	if (!line) {
		state.starting = FALSE;
		if (!state.url)
			show_error ("Mejlassistenten kunde inte starta.",
				error ? error->message :
				"Kör \"evolution-mcp admin\" i en terminal för att se felet.");
		g_clear_error (&error);
		g_object_unref (stream);
		return;
	}

	if (!state.url && g_str_has_prefix (line, "URL ")) {
		state.url = g_strdup (line + 4);
		state.starting = FALSE;
		present_window (state.pending_fragment);
		g_clear_pointer (&state.pending_fragment, g_free);
	}
	g_free (line);

	/* Keep draining stdout so the server never blocks on a full pipe. */
	g_data_input_stream_read_line_async (stream, G_PRIORITY_DEFAULT, NULL, read_line_cb, NULL);
}

static void
open_admin (const gchar *fragment)
{
	gchar *program;
	GError *error = NULL;
	GDataInputStream *out;

	if (state.url) {
		present_window (fragment);
		return;
	}

	g_free (state.pending_fragment);
	state.pending_fragment = g_strdup (fragment);
	if (state.starting)
		return;

	program = find_evolution_mcp ();
	if (!program) {
		show_error ("Hittar inte programmet evolution-mcp.",
			"Installera det med \"uv tool install .\" i katalogen Evolution_admin, "
			"eller ange sökvägen i miljövariabeln EVOLUTION_MCP_BIN.");
		return;
	}

	state.proc = g_subprocess_new (
		G_SUBPROCESS_FLAGS_STDIN_PIPE | G_SUBPROCESS_FLAGS_STDOUT_PIPE,
		&error, program, "admin", "--embedded", NULL);
	g_free (program);

	if (!state.proc) {
		show_error ("Mejlassistenten kunde inte starta.", error->message);
		g_clear_error (&error);
		return;
	}

	state.starting = TRUE;
	/* Holding stdin open keeps the server alive; it exits when this end
	 * closes, which also happens if Evolution crashes. */
	state.stdin_pipe = g_object_ref (g_subprocess_get_stdin_pipe (state.proc));
	out = g_data_input_stream_new (g_subprocess_get_stdout_pipe (state.proc));
	g_data_input_stream_read_line_async (out, G_PRIORITY_DEFAULT, NULL, read_line_cb, NULL);
	g_subprocess_wait_async (state.proc, NULL, server_exited_cb, NULL);
}

static void
remember_parent (gpointer shell_view)
{
	EShellWindow *shell_window = e_shell_view_get_shell_window (E_SHELL_VIEW (shell_view));

	state.parent = GTK_WINDOW (shell_window);
}

#define MENU_LABEL N_("_Mejlassistent")

#if EMCP_EUI

static void
action_run_cb (EUIAction *action, GVariant *parameter, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("run:start");
}

static void
action_ai_cb (EUIAction *action, GVariant *parameter, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("ai");
}

static void
action_settings_cb (EUIAction *action, GVariant *parameter, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("accounts");
}

static void
action_open_cb (EUIAction *action, GVariant *parameter, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("run");
}

gboolean evolution_mcp_mail_shell_view_init (EUIManager *ui_manager, EShellView *shell_view);

gboolean
evolution_mcp_mail_shell_view_init (EUIManager *ui_manager, EShellView *shell_view)
{
	static const gchar *eui =
		"<eui>"
		  "<menu id='main-menu'>"
		    "<placeholder id='custom-menus'>"
		      "<submenu action='evolution-mcp-menu'>"
			"<item action='evolution-mcp-run'/>"
			"<item action='evolution-mcp-open'/>"
			"<separator/>"
			"<item action='evolution-mcp-ai'/>"
			"<item action='evolution-mcp-settings'/>"
		      "</submenu>"
		    "</placeholder>"
		  "</menu>"
		"</eui>";

	static const EUIActionEntry entries[] = {
		{ "evolution-mcp-menu", NULL, MENU_LABEL, NULL, NULL, NULL, NULL, NULL, NULL },
		{ "evolution-mcp-run", "system-run", N_("Kör _triage nu"), NULL,
		  N_("Låt AI:n gå igenom inkorgen"), action_run_cb, NULL, NULL, NULL },
		{ "evolution-mcp-open", "utilities-system-monitor", N_("Visa _körningar"), NULL,
		  N_("Visa resultatet av senaste körningen"), action_open_cb, NULL, NULL, NULL },
		{ "evolution-mcp-ai", "preferences-system", N_("Välj _AI…"), NULL,
		  N_("Lokal LLM, Claude, Codex eller agy"), action_ai_cb, NULL, NULL, NULL },
		{ "evolution-mcp-settings", "preferences-other", N_("_Inställningar…"), NULL,
		  N_("Konton, mappar, prioritering och regler"), action_settings_cb, NULL, NULL, NULL }
	};

	e_ui_manager_add_actions_with_eui_data (ui_manager, "evolution-mcp", NULL,
		entries, G_N_ELEMENTS (entries), shell_view, eui);

	return TRUE;
}

#else /* GtkUIManager, Evolution 3.52 and earlier */

static void
action_run_cb (GtkAction *action, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("run:start");
}

static void
action_ai_cb (GtkAction *action, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("ai");
}

static void
action_settings_cb (GtkAction *action, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("accounts");
}

static void
action_open_cb (GtkAction *action, gpointer user_data)
{
	remember_parent (user_data);
	open_admin ("run");
}

gboolean evolution_mcp_mail_shell_view_init (GtkUIManager *ui_manager, EShellView *shell_view);

gboolean
evolution_mcp_mail_shell_view_init (GtkUIManager *ui_manager, EShellView *shell_view)
{
	static GtkActionEntry entries[] = {
		{ "evolution-mcp-menu", NULL, MENU_LABEL, NULL, NULL, NULL },
		{ "evolution-mcp-run", "system-run", N_("Kör _triage nu"), NULL,
		  N_("Låt AI:n gå igenom inkorgen"), G_CALLBACK (action_run_cb) },
		{ "evolution-mcp-open", "utilities-system-monitor", N_("Visa _körningar"), NULL,
		  N_("Visa resultatet av senaste körningen"), G_CALLBACK (action_open_cb) },
		{ "evolution-mcp-ai", "preferences-system", N_("Välj _AI…"), NULL,
		  N_("Lokal LLM, Claude, Codex eller agy"), G_CALLBACK (action_ai_cb) },
		{ "evolution-mcp-settings", "preferences-other", N_("_Inställningar…"), NULL,
		  N_("Konton, mappar, prioritering och regler"), G_CALLBACK (action_settings_cb) }
	};
	GtkActionGroup *action_group;

	action_group = gtk_action_group_new ("evolution-mcp");
	gtk_action_group_add_actions (action_group, entries, G_N_ELEMENTS (entries), shell_view);
	gtk_ui_manager_insert_action_group (ui_manager, action_group, 0);
	g_object_unref (action_group);

	return TRUE;
}

#endif

gint
e_plugin_lib_enable (EPlugin *ep, gint enable)
{
	if (!enable && state.proc) {
		/* Closing stdin makes the server exit by itself. */
		g_output_stream_close (state.stdin_pipe, NULL, NULL);
		g_clear_object (&state.stdin_pipe);
	}

	return 0;
}
