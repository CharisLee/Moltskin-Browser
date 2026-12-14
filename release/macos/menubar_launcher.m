// Native macOS Menu Bar & Lifecycle Supervisor for standalone Moltskin.app.
//
// Features:
// 1. Zero-Terminal double-click launch: resolves bundled standalone Python, backend
//    app code, and Moltskin Browser.app relative to [[NSBundle mainBundle] bundlePath]
//    so Moltskin.app works from /Applications, ~/Applications, or any folder.
// 2. Single-instance per MOLTSKIN_DATA_DIR: double-clicking Moltskin.app again
//    immediately focuses or reopens the Control Panel window.
// 3. Persistent macOS Menu Bar status item (NSStatusItem) showing live running
//    window count, quick reopen, data folder shortcut, and one-click graceful quit.
// 4. Graceful shutdown on Quit (Cmd+Q) and macOS PowerOff/Reboot/Logout
//    (NSWorkspaceWillPowerOffNotification): flushes cookies & SQLite before exit.

#import <Cocoa/Cocoa.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

@interface MoltskinAppDelegate : NSObject <NSApplicationDelegate, NSMenuDelegate>
@property(nonatomic, strong) NSStatusItem *statusItem;
@property(nonatomic, strong) NSMenuItem *headerItem;
@property(nonatomic, copy) NSString *bundlePath;
@property(nonatomic, copy) NSString *pythonPath;
@property(nonatomic, copy) NSString *appRootPath;
@property(nonatomic, copy) NSString *openPanelScript;
@property(nonatomic, copy) NSString *browserAppPath;
@property(nonatomic, copy) NSString *dataDirPath;
@property(nonatomic, copy) NSString *portString;
@property(nonatomic, copy) NSString *versionString;
@property(nonatomic, copy) NSString *appDisplayName;
@property(nonatomic, copy) NSString *bundleIdentifier;
@property(nonatomic, assign) BOOL quitting;
@property(nonatomic, assign) BOOL panelOpenedOnce;
@property(nonatomic, assign) BOOL watchdogBusy;
@property(nonatomic, strong) NSTimer *residencyTimer;
@property(nonatomic, strong) dispatch_source_t sigTermSource;
@property(nonatomic, strong) dispatch_source_t sigIntSource;
@end

@implementation MoltskinAppDelegate

- (NSDictionary<NSString *, NSString *> *)runtimeEnvironment {
  NSMutableDictionary<NSString *, NSString *> *env =
      [[[NSProcessInfo processInfo] environment] mutableCopy];
  env[@"PYTHONNOUSERSITE"] = @"1";
  env[@"PYTHONDONTWRITEBYTECODE"] = @"1";
  env[@"PYTHONUTF8"] = @"1";
  env[@"PYTHONPATH"] = self.appRootPath;
  env[@"MOLTSKIN_DATA_DIR"] = self.dataDirPath;
  env[@"MOLTSKIN_CHROMIUM_BINARY"] = self.browserAppPath;
  if (self.portString.length > 0) {
    env[@"MOLTSKIN_PORT"] = self.portString;
  }
  if (self.appDisplayName.length > 0) {
    env[@"MOLTSKIN_PANEL_APP_NAME"] = self.appDisplayName;
  }
  if (self.bundleIdentifier.length > 0) {
    env[@"MOLTSKIN_PANEL_BUNDLE_ID"] =
        [self.bundleIdentifier stringByAppendingString:@".panel"];
  }
  if (!env[@"MOLTSKIN_SEED_DEFAULTS"]) {
    env[@"MOLTSKIN_SEED_DEFAULTS"] = @"1";
  }
  return env;
}

- (NSData *)runOpenPanelWithArgs:(NSArray<NSString *> *)args
                     waitForExit:(BOOL)waitForExit
                      timeoutSec:(NSTimeInterval)timeoutSec {
  NSTask *task = [[NSTask alloc] init];
  task.executableURL = [NSURL fileURLWithPath:self.pythonPath];
  NSMutableArray<NSString *> *fullArgs =
      [NSMutableArray arrayWithObject:self.openPanelScript];
  [fullArgs addObjectsFromArray:args];
  task.arguments = fullArgs;
  task.currentDirectoryURL = [NSURL fileURLWithPath:self.appRootPath];
  task.environment = [self runtimeEnvironment];

  NSPipe *outPipe = waitForExit ? [NSPipe pipe] : nil;
  if (outPipe) {
    task.standardOutput = outPipe;
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
  } else {
    task.standardOutput = [NSFileHandle fileHandleWithNullDevice];
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
  }

  NSError *err = nil;
  if (![task launchAndReturnError:&err]) {
    return nil;
  }
  if (!waitForExit) {
    return nil;
  }

  NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:timeoutSec];
  while (task.isRunning && [deadline timeIntervalSinceNow] > 0) {
    [NSThread sleepForTimeInterval:0.05];
  }
  if (task.isRunning) {
    [task terminate];
    return nil;
  }
  return [[outPipe fileHandleForReading] readDataToEndOfFile];
}

- (void)refreshStatusAsync {
  if (self.quitting) return;
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
    NSData *raw = [self runOpenPanelWithArgs:@[ @"--status" ]
                                 waitForExit:YES
                                  timeoutSec:2.5];
    NSString *label = [NSString
        stringWithFormat:@"%@ %@ · 待机中", self.appDisplayName, self.versionString];
    if (raw.length > 0) {
      NSDictionary *json =
          [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
      if ([json isKindOfClass:[NSDictionary class]] &&
          [json[@"online"] boolValue]) {
        NSInteger running = [json[@"running_profiles"] integerValue];
        if (running > 0) {
          label = [NSString
              stringWithFormat:@"%@ %@ · %ld 个窗口运行中",
                               self.appDisplayName, self.versionString, (long)running];
        } else {
          label = [NSString
              stringWithFormat:@"%@ %@ · 服务运行中", self.appDisplayName, self.versionString];
        }
      }
    }
    dispatch_async(dispatch_get_main_queue(), ^{
      if (!self.quitting) {
        self.headerItem.title = label;
      }
    });
  });
}

- (void)openPanel:(id)sender {
  if (self.quitting) return;
  self.headerItem.title =
      [NSString stringWithFormat:@"%@ %@ · 正在打开面板…", self.appDisplayName, self.versionString];
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
    [self runOpenPanelWithArgs:@[ @"--show-errors" ]
                   waitForExit:YES
                    timeoutSec:35.0];
    self.panelOpenedOnce = YES;
    [self refreshStatusAsync];
  });
}

- (BOOL)isBackgroundResidentEnabled {
  NSString *flagPath =
      [self.dataDirPath stringByAppendingPathComponent:@"background_resident"];
  NSString *val = [NSString stringWithContentsOfFile:flagPath
                                            encoding:NSUTF8StringEncoding
                                               error:nil];
  if (!val) return YES;
  NSString *trimmed =
      [val stringByTrimmingCharactersInSet:[NSCharacterSet
                                               whitespaceAndNewlineCharacterSet]];
  return ![trimmed isEqualToString:@"0"];
}

- (void)checkAutoExitWhenNonResident:(NSTimer *)timer {
  if (self.quitting || !self.panelOpenedOnce || self.watchdogBusy) return;
  if ([self isBackgroundResidentEnabled]) return;
  self.watchdogBusy = YES;
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
    NSData *raw = [self runOpenPanelWithArgs:@[ @"--status" ]
                                 waitForExit:YES
                                  timeoutSec:2.5];
    BOOL shouldExit = NO;
    if (raw.length > 0) {
      NSDictionary *json =
          [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
      if ([json isKindOfClass:[NSDictionary class]]) {
        BOOL bgResident = json[@"background_resident"]
                              ? [json[@"background_resident"] boolValue]
                              : [self isBackgroundResidentEnabled];
        BOOL panelOpen = [json[@"panel_open"] boolValue];
        NSInteger running = [json[@"running_profiles"] integerValue];
        if (!bgResident && !panelOpen && running == 0) {
          shouldExit = YES;
        }
      }
    }
    dispatch_async(dispatch_get_main_queue(), ^{
      self.watchdogBusy = NO;
      if (shouldExit && !self.quitting) {
        [self performGracefulQuitAndExit:YES];
      }
    });
  });
}

- (void)openInSystemBrowser:(id)sender {
  if (self.quitting) return;
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
    // Ensure service is up before opening URL
    NSData *raw = [self runOpenPanelWithArgs:@[ @"--status" ]
                                 waitForExit:YES
                                  timeoutSec:2.0];
    BOOL online = NO;
    NSInteger activePort = [self.portString integerValue] ?: 8765;
    if (raw.length > 0) {
      NSDictionary *json =
          [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
      if ([json isKindOfClass:[NSDictionary class]]) {
        online = [json[@"online"] boolValue];
        if ([json[@"port"] integerValue] > 0) {
          activePort = [json[@"port"] integerValue];
        }
      }
    }
    if (!online) {
      [self runOpenPanelWithArgs:@[ @"--show-errors" ]
                     waitForExit:YES
                      timeoutSec:25.0];
      NSData *rawAfter = [self runOpenPanelWithArgs:@[ @"--status" ]
                                        waitForExit:YES
                                         timeoutSec:2.0];
      if (rawAfter.length > 0) {
        NSDictionary *jsonAfter = [NSJSONSerialization JSONObjectWithData:rawAfter
                                                                  options:0
                                                                    error:nil];
        if ([jsonAfter isKindOfClass:[NSDictionary class]] &&
            [jsonAfter[@"port"] integerValue] > 0) {
          activePort = [jsonAfter[@"port"] integerValue];
        }
      }
    }
    dispatch_async(dispatch_get_main_queue(), ^{
      NSString *urlStr = [NSString
          stringWithFormat:@"http://127.0.0.1:%ld/#/windows", (long)activePort];
      [[NSWorkspace sharedWorkspace] openURL:[NSURL URLWithString:urlStr]];
    });
  });
}

- (void)openDataDirectory:(id)sender {
  [[NSFileManager defaultManager] createDirectoryAtPath:self.dataDirPath
                            withIntermediateDirectories:YES
                                             attributes:nil
                                                  error:nil];
  [[NSWorkspace sharedWorkspace]
      openURL:[NSURL fileURLWithPath:self.dataDirPath]];
}

- (void)performGracefulQuitAndExit:(BOOL)terminateApp {
  if (self.quitting) return;
  self.quitting = YES;
  [self.residencyTimer invalidate];
  self.residencyTimer = nil;
  if (self.headerItem) {
    self.headerItem.title = @"正在安全保存并关闭所有环境…";
  }
  [self runOpenPanelWithArgs:@[ @"--quit" ] waitForExit:YES timeoutSec:15.0];
  if (terminateApp) {
    [NSApp terminate:nil];
  }
}

- (void)quitMoltskin:(id)sender {
  [self performGracefulQuitAndExit:YES];
}

- (void)handlePowerOff:(NSNotification *)note {
  [self performGracefulQuitAndExit:NO];
}

- (void)menuWillOpen:(NSMenu *)menu {
  [self refreshStatusAsync];
}

- (void)setupStatusBar {
  self.statusItem = [[NSStatusBar systemStatusBar]
      statusItemWithLength:NSSquareStatusItemLength];
  NSStatusBarButton *btn = self.statusItem.button;
  btn.toolTip = [NSString stringWithFormat:@"%@ 指纹浏览器工作台", self.appDisplayName];

  NSString *iconPath = [[[NSBundle mainBundle] resourcePath]
      stringByAppendingPathComponent:@"statusbar.png"];
  NSImage *img = [[NSImage alloc] initWithContentsOfFile:iconPath];
  if (img) {
    img.size = NSMakeSize(18, 18);
    img.template = YES;
    btn.image = img;
  } else {
    btn.title = @"M";
  }

  NSMenu *menu = [[NSMenu alloc] initWithTitle:self.appDisplayName];
  menu.delegate = self;

  self.headerItem = [[NSMenuItem alloc]
      initWithTitle:[NSString stringWithFormat:@"%@ %@ · 正在启动…",
                                               self.appDisplayName,
                                               self.versionString]
             action:nil
      keyEquivalent:@""];
  self.headerItem.enabled = NO;
  [menu addItem:self.headerItem];
  [menu addItem:[NSMenuItem separatorItem]];

  NSMenuItem *openItem =
      [[NSMenuItem alloc] initWithTitle:@"打开主控面板"
                                 action:@selector(openPanel:)
                          keyEquivalent:@"o"];
  openItem.target = self;
  [menu addItem:openItem];

  NSMenuItem *webItem =
      [[NSMenuItem alloc] initWithTitle:@"在系统浏览器中打开"
                                 action:@selector(openInSystemBrowser:)
                          keyEquivalent:@""];
  webItem.target = self;
  [menu addItem:webItem];

  NSMenuItem *dataItem =
      [[NSMenuItem alloc] initWithTitle:@"打开本地数据目录"
                                 action:@selector(openDataDirectory:)
                          keyEquivalent:@""];
  dataItem.target = self;
  [menu addItem:dataItem];

  [menu addItem:[NSMenuItem separatorItem]];

  NSMenuItem *quitItem =
      [[NSMenuItem alloc] initWithTitle:[NSString stringWithFormat:@"安全退出 %@", self.appDisplayName]
                                 action:@selector(quitMoltskin:)
                          keyEquivalent:@"q"];
  quitItem.target = self;
  [menu addItem:quitItem];

  self.statusItem.menu = menu;
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
  [self setupStatusBar];

  [[[NSWorkspace sharedWorkspace] notificationCenter]
      addObserver:self
         selector:@selector(handlePowerOff:)
             name:NSWorkspaceWillPowerOffNotification
           object:nil];

  signal(SIGTERM, SIG_IGN);
  signal(SIGINT, SIG_IGN);
  self.sigTermSource = dispatch_source_create(
      DISPATCH_SOURCE_TYPE_SIGNAL, SIGTERM, 0, dispatch_get_main_queue());
  __weak typeof(self) weakSelf = self;
  dispatch_source_set_event_handler(self.sigTermSource, ^{
    [weakSelf performGracefulQuitAndExit:YES];
  });
  dispatch_resume(self.sigTermSource);

  self.sigIntSource = dispatch_source_create(
      DISPATCH_SOURCE_TYPE_SIGNAL, SIGINT, 0, dispatch_get_main_queue());
  dispatch_source_set_event_handler(self.sigIntSource, ^{
    [weakSelf performGracefulQuitAndExit:YES];
  });
  dispatch_resume(self.sigIntSource);

  // Watchdog: when background residency is turned OFF, cleanly exit once panel & windows close
  self.residencyTimer =
      [NSTimer scheduledTimerWithTimeInterval:3.0
                                       target:self
                                     selector:@selector(checkAutoExitWhenNonResident:)
                                     userInfo:nil
                                      repeats:YES];

  // Immediately open the desktop Control Panel unless launched in background mode
  NSArray<NSString *> *procArgs = [[NSProcessInfo processInfo] arguments];
  if (![procArgs containsObject:@"--menubar-only"]) {
    [self openPanel:nil];
  } else {
    [self refreshStatusAsync];
  }
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender
                    hasVisibleWindows:(BOOL)flag {
  [self openPanel:nil];
  return NO;
}

@end

int main(int argc, const char *argv[]) {
  @autoreleasepool {
    NSBundle *bundle = [NSBundle mainBundle];
    NSString *bundlePath = [bundle bundlePath];
    NSString *resPath = [bundle resourcePath];
    NSString *pythonPath =
        [resPath stringByAppendingPathComponent:@"python/bin/python3"];
    NSString *appRoot = [resPath stringByAppendingPathComponent:@"app"];
    NSString *openPanelScript =
        [appRoot stringByAppendingPathComponent:@"chromium/open_panel.py"];
    NSString *browserApp =
        [resPath stringByAppendingPathComponent:@"Moltskin Browser.app"];

    NSDictionary *env = [[NSProcessInfo processInfo] environment];
    NSString *displayName =
        [bundle objectForInfoDictionaryKey:@"CFBundleDisplayName"]
            ?: ([bundle objectForInfoDictionaryKey:@"CFBundleName"] ?: @"Moltskin");
    NSString *bundleId =
        [bundle objectForInfoDictionaryKey:@"CFBundleIdentifier"]
            ?: @"org.moltskin.app";
    NSString *plistDataName =
        [bundle objectForInfoDictionaryKey:@"MoltskinDataDirName"] ?: @"Moltskin";
    NSString *plistPort =
        [bundle objectForInfoDictionaryKey:@"MoltskinDefaultPort"] ?: @"";
    NSString *dataDir = env[@"MOLTSKIN_DATA_DIR"];
    if (dataDir.length == 0) {
      NSString *appSupport = [NSSearchPathForDirectoriesInDomains(
          NSApplicationSupportDirectory, NSUserDomainMask, YES) firstObject];
      dataDir = [appSupport stringByAppendingPathComponent:plistDataName];
    } else {
      dataDir = [dataDir stringByExpandingTildeInPath];
    }
    NSString *portStr = env[@"MOLTSKIN_PORT"] ?: plistPort;
    NSString *verStr =
        [bundle objectForInfoDictionaryKey:@"CFBundleShortVersionString"]
            ?: @"0.9";

    [[NSFileManager defaultManager]
              createDirectoryAtPath:dataDir
        withIntermediateDirectories:YES
                         attributes:@{NSFilePosixPermissions : @(0700)}
                              error:nil];

    NSFileManager *fm = [NSFileManager defaultManager];
    if (![fm isExecutableFileAtPath:pythonPath] ||
        ![fm fileExistsAtPath:openPanelScript]) {
      NSApplication *errApp = [NSApplication sharedApplication];
      [errApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
      NSAlert *alert = [[NSAlert alloc] init];
      alert.alertStyle = NSAlertStyleCritical;
      alert.messageText = @"Moltskin 应用包不完整";
      alert.informativeText =
          @"未找到内置运行环境，请重新从官方 DMG 安装包将 Moltskin 拖入 Applications。";
      [alert runModal];
      return 1;
    }

    MoltskinAppDelegate *delegate = [[MoltskinAppDelegate alloc] init];
    delegate.bundlePath = bundlePath;
    delegate.pythonPath = pythonPath;
    delegate.appRootPath = appRoot;
    delegate.openPanelScript = openPanelScript;
    delegate.browserAppPath = browserApp;
    delegate.dataDirPath = dataDir;
    delegate.portString = portStr;
    delegate.versionString = verStr;
    delegate.appDisplayName = displayName;
    delegate.bundleIdentifier = bundleId;

    // Single-instance check per MOLTSKIN_DATA_DIR
    NSString *lockPath =
        [dataDir stringByAppendingPathComponent:@"menubar-agent.lock"];
    int lockFd = open([lockPath fileSystemRepresentation], O_CREAT | O_RDWR, 0600);
    if (lockFd >= 0 && flock(lockFd, LOCK_EX | LOCK_NB) != 0) {
      // Another Moltskin Menu Bar Agent already owns this data directory:
      // simply bring the Control Panel window forward (or reopen it) and exit.
      [delegate runOpenPanelWithArgs:@[ @"--show-errors" ]
                         waitForExit:YES
                          timeoutSec:25.0];
      return 0;
    }

    NSApplication *app = [NSApplication sharedApplication];
    [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
    app.delegate = delegate;
    [app run];
  }
  return 0;
}
