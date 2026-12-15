// macOS native window chrome & Dock reopen handler for Moltskin.app (Control Panel window only).
//
// 1. Styles the Control Panel NSWindow titlebar to match Moltskin's active UI theme
//    (Light Aqua #f5f7fb or Dark Aqua #0f141c) with hidden browser-tab title text, and
//    updates live via NSDistributedNotificationCenter when the user switches Light/Dark.
// 2. Fixes upstream Chromium's -[AppController applicationShouldHandleReopen:hasVisibleWindows:]
//    ignoring TYPE_APP (--app=...) windows when clicking the Dock icon.
//
// Loaded ONLY into Moltskin.app (never into fingerprint browser profiles); immediately
// strips DYLD_INSERT_LIBRARIES so child processes do not inherit it.

#import <Cocoa/Cocoa.h>
#import <objc/runtime.h>
#include <mach-o/dyld.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern char **environ;

static char *g_exec_path = NULL;
static char *g_user_data_dir = NULL;
static char *g_app_url = NULL;
static char *g_self_dylib_path = NULL;
static char *g_theme_file_path = NULL;

static BOOL panel_wants_dark_mode(void) {
  if (!g_theme_file_path || !*g_theme_file_path) return NO;
  FILE *fp = fopen(g_theme_file_path, "r");
  if (!fp) return NO;
  char buf[32] = {0};
  size_t n = fread(buf, 1, sizeof(buf) - 1, fp);
  fclose(fp);
  if (n == 0) return NO;
  buf[n] = '\0';
  return strncmp(buf, "dark", 4) == 0;
}

static void style_panel_nswindow(NSWindow *win) {
  if (!win || win.level != NSNormalWindowLevel) return;
  NSString *clsName = NSStringFromClass([win class]);
  if ([clsName rangeOfString:@"StatusBar"].location != NSNotFound) return;
  NSRect frame = win.frame;
  if (frame.size.width < 240 || frame.size.height < 160) return;

  BOOL dark = panel_wants_dark_mode();
  NSAppearance *targetAppearance = [NSAppearance appearanceNamed:(dark ? NSAppearanceNameDarkAqua : NSAppearanceNameAqua)];
  if (targetAppearance && win.appearance != targetAppearance) {
    win.appearance = targetAppearance;
  }
  if (win.titleVisibility != NSWindowTitleHidden) {
    win.titleVisibility = NSWindowTitleHidden;
  }
  if (!win.titlebarAppearsTransparent) {
    win.titlebarAppearsTransparent = YES;
  }
  NSColor *studioBg = dark
      ? [NSColor colorWithSRGBRed:15.0 / 255.0
                            green:20.0 / 255.0
                             blue:28.0 / 255.0
                            alpha:1.0]
      : [NSColor colorWithSRGBRed:245.0 / 255.0
                            green:247.0 / 255.0
                             blue:251.0 / 255.0
                            alpha:1.0];
  if (![win.backgroundColor isEqual:studioBg]) {
    win.backgroundColor = studioBg;
  }
}

static void sweep_and_style_windows(void) {
  BOOL dark = panel_wants_dark_mode();
  NSAppearance *targetAppearance = [NSAppearance appearanceNamed:(dark ? NSAppearanceNameDarkAqua : NSAppearanceNameAqua)];
  if (targetAppearance && [NSApp appearance] != targetAppearance) {
    [NSApp setAppearance:targetAppearance];
  }
  for (NSWindow *win in [NSApp windows]) {
    style_panel_nswindow(win);
  }
}

static BOOL moltskin_reopen(id self, SEL _cmd, NSApplication *app, BOOL hasVisible) {
  NSWindow *visibleTarget = nil;
  NSWindow *miniTarget = nil;

  for (NSWindow *win in [app orderedWindows]) {
    if (win.level != NSNormalWindowLevel) continue;
    NSRect frame = win.frame;
    if (frame.size.width < 240 || frame.size.height < 160) continue;
    style_panel_nswindow(win);
    if (win.isMiniaturized) {
      if (!miniTarget) miniTarget = win;
    } else if (win.isVisible) {
      visibleTarget = win;
      break;
    }
  }

  if (visibleTarget) {
    [visibleTarget makeKeyAndOrderFront:nil];
    [app activateIgnoringOtherApps:YES];
    return NO;
  }
  if (miniTarget) {
    [miniTarget deminiaturize:nil];
    [app activateIgnoringOtherApps:YES];
    return NO;
  }

  // All windows were closed via Cmd+W while Moltskin.app remained in Dock:
  // ask Chromium's ProcessSingleton to reopen the --app Control Panel window.
  if (g_exec_path && g_user_data_dir && g_app_url) {
    char arg_udd[2048];
    char arg_app[1024];
    snprintf(arg_udd, sizeof(arg_udd), "--user-data-dir=%s", g_user_data_dir);
    snprintf(arg_app, sizeof(arg_app), "--app=%s", g_app_url);
    char *argv[] = {g_exec_path, arg_udd, "--no-first-run", "--no-default-browser-check", arg_app, NULL};
    pid_t pid = 0;
    posix_spawn(&pid, g_exec_path, NULL, NULL, argv, environ);
  }
  return NO;
}

static void install_reopen_hook(void) {
  id delegate = [NSApp delegate];
  if (!delegate) return;
  Class cls = [delegate class];
  SEL sel = @selector(applicationShouldHandleReopen:hasVisibleWindows:);
  Method m = class_getInstanceMethod(cls, sel);
  if (m) {
    method_setImplementation(m, (IMP)moltskin_reopen);
  } else {
    class_addMethod(cls, sel, (IMP)moltskin_reopen, "c@:@c");
  }
}

__attribute__((constructor)) static void moltskin_panel_dock_init(void) {
  const char *dyld = getenv("DYLD_INSERT_LIBRARIES");
  if (dyld && *dyld) g_self_dylib_path = strdup(dyld);
  unsetenv("DYLD_INSERT_LIBRARIES");

  const char *udd = getenv("MOLTSKIN_PANEL_UDD");
  const char *url = getenv("MOLTSKIN_PANEL_APP_URL");
  const char *theme_file = getenv("MOLTSKIN_PANEL_THEME_FILE");
  if (udd && *udd) g_user_data_dir = strdup(udd);
  if (url && *url) g_app_url = strdup(url);
  if (theme_file && *theme_file) g_theme_file_path = strdup(theme_file);

  uint32_t sz = 0;
  _NSGetExecutablePath(NULL, &sz);
  if (sz > 0) {
    g_exec_path = (char *)malloc(sz + 1);
    if (_NSGetExecutablePath(g_exec_path, &sz) != 0) {
      free(g_exec_path);
      g_exec_path = NULL;
    }
  }

  NSNotificationCenter *nc = [NSNotificationCenter defaultCenter];
  NSDistributedNotificationCenter *dnc = [NSDistributedNotificationCenter defaultCenter];
  [dnc addObserverForName:@"com.moltskin.panel.themeChanged"
                   object:nil
                    queue:[NSOperationQueue mainQueue]
               usingBlock:^(NSNotification *note) {
                 sweep_and_style_windows();
               }];
  [nc addObserverForName:NSApplicationDidFinishLaunchingNotification
                  object:nil
                   queue:[NSOperationQueue mainQueue]
              usingBlock:^(NSNotification *note) {
                install_reopen_hook();
                sweep_and_style_windows();
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.25 * NSEC_PER_SEC)),
                               dispatch_get_main_queue(), ^{
                                 sweep_and_style_windows();
                               });
              }];

  for (NSNotificationName name in @[
         NSWindowDidBecomeMainNotification,
         NSWindowDidBecomeKeyNotification,
         NSWindowDidDeminiaturizeNotification
       ]) {
    [nc addObserverForName:name
                    object:nil
                     queue:[NSOperationQueue mainQueue]
                usingBlock:^(NSNotification *note) {
                  if ([note.object isKindOfClass:[NSWindow class]]) {
                    style_panel_nswindow((NSWindow *)note.object);
                  }
                }];
  }
}
