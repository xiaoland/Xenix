#import <Sparkle/Sparkle.h>

// Called only on Qt's main thread. Sparkle owns its scheduler, UI and relaunch.
static SPUStandardUpdaterController *controller;

bool xenix_update(bool interactive) {
    @autoreleasepool {
        if (![NSThread isMainThread]) return false;
        if (!controller) {
            controller = [[SPUStandardUpdaterController alloc] initWithStartingUpdater:NO
                updaterDelegate:nil userDriverDelegate:nil];
            if (![controller.updater startUpdater:nil]) {
                controller = nil;
                return false;
            }
        }
        if (interactive) [controller checkForUpdates:nil];
        return true;
    }
}
