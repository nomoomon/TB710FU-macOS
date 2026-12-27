// One LaunchServices invocation per screenshot. No daemon, shell or input hook.
#import <Cocoa/Cocoa.h>
#import <CommonCrypto/CommonDigest.h>
#import <IOKit/IOKitLib.h>
#import <ImageIO/ImageIO.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int requestDir = -1;
static NSString *requestID;
static CGDirectDisplayID mainDisplay;

static int privateDirectory(int parent, const char *name) {
    int fd = openat(parent, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    struct stat st;
    if (fd < 0) return -1;
    if (fstat(fd, &st) || st.st_uid != getuid() || (st.st_mode & 07777) != 0700) {
        close(fd);
        return -1;
    }
    return fd;
}

static int openRequest(const char *token) {
    if (strlen(token) != 32 || strspn(token, "0123456789abcdef") != 32) return -1;
    struct passwd *account = getpwuid(getuid());
    if (!account || !account->pw_dir || account->pw_dir[0] != '/') return -1;
    int home = open(account->pw_dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC);
    if (home < 0) return -1;
    int base = privateDirectory(home, ".tb710fu-test-screenshot");
    close(home);
    if (base < 0) return -1;
    int dir = privateDirectory(base, token);
    close(base);
    if (dir < 0) return -1;
    struct stat st;
    const char *files[] = {"image.png", "result.json", ".image.tmp", ".result.tmp"};
    for (size_t i = 0; i < sizeof(files) / sizeof(files[0]); i++) {
        if (fstatat(dir, files[i], &st, AT_SYMLINK_NOFOLLOW) == 0 || errno != ENOENT) {
            close(dir);
            return -1;
        }
    }
    return dir;
}

static BOOL publish(NSData *data, const char *temp, const char *name) {
    if (!data.length) return NO;
    int fd = openat(requestDir, temp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return NO;
    const uint8_t *bytes = data.bytes;
    size_t left = data.length;
    while (left) {
        ssize_t n = write(fd, bytes, left);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        bytes += n;
        left -= n;
    }
    if (close(fd) == 0 && !left && !renameatx_np(requestDir, temp, requestDir, name, RENAME_EXCL))
        return YES;
    unlinkat(requestDir, temp, 0);
    return NO;
}

static NSString *sessionError(void) {
    struct stat console;
    NSDictionary *session = CFBridgingRelease(CGSessionCopyCurrentDictionary());
    if (stat("/dev/console", &console) || console.st_uid != getuid() ||
        ![session[(__bridge NSString *)kCGSessionUserIDKey] isEqual:@(getuid())] ||
        ![session[(__bridge NSString *)kCGSessionOnConsoleKey] isEqual:@YES] ||
        ![session[(__bridge NSString *)kCGSessionLoginDoneKey] isEqual:@YES])
        return @"wrong_session";

    // The Quartz lock flag can be absent when unlocked. Require an explicit
    // unlocked value from the same IORegistry root property observed on TB710FU.
    io_registry_entry_t root = IORegistryGetRootEntry(kIOMainPortDefault);
    if (!root) return @"lock_unknown";
    id locked = CFBridgingRelease(IORegistryEntryCreateCFProperty(
        root, CFSTR("IOConsoleLocked"), kCFAllocatorDefault, 0));
    IOObjectRelease(root);
    if (![locked isKindOfClass:NSNumber.class]) return @"lock_unknown";
    if ([locked boolValue] || [session[@"CGSSessionScreenIsLocked"] boolValue]) return @"locked";
    if (!mainDisplay || mainDisplay != CGMainDisplayID() || !CGDisplayIsActive(mainDisplay) ||
        CGDisplayIsAsleep(mainDisplay)) return @"display_unavailable";
    return nil;
}

static NSString *captureError(void) {
    NSString *error = sessionError();
    if (error) return error;
    return CGPreflightScreenCaptureAccess() ? nil : @"permission_denied";
}

static NSData *responseJSON(NSString *error, NSUInteger length, NSString *hash) {
    // Objective-C boxes a comparison as an integer, but the protocol requires a JSON boolean.
    NSMutableDictionary *result = [@{@"id":requestID, @"ok":(error ? @NO : @YES),
                                     @"code":error ?: @"ok"} mutableCopy];
    if (!error) {
        result[@"bytes"] = @(length);
        result[@"sha256"] = hash;
    }
    return [NSJSONSerialization dataWithJSONObject:result options:0 error:NULL];
}

// Serialize the timeout and both completion handlers on the main queue.
static void finish(NSString *error, NSData *png) __attribute__((noreturn));
static void finish(NSString *error, NSData *png) {
    NSMutableString *hash = [NSMutableString string];
    if (!error) {
        if (!png.length || png.length > UINT32_MAX) error = @"encode_failed";
        else {
            unsigned char digest[CC_SHA256_DIGEST_LENGTH];
            CC_SHA256(png.bytes, (CC_LONG)png.length, digest);
            for (size_t i = 0; i < sizeof(digest); i++) [hash appendFormat:@"%02x", digest[i]];
            error = captureError();
            if (!error && !publish(png, ".image.tmp", "image.png")) error = @"write_failed";
        }
    }
    NSData *json = responseJSON(error, png.length, hash);
    BOOL published = publish(json, ".result.tmp", "result.json");
    if (!published && !error) unlinkat(requestDir, "image.png", 0);
    close(requestDir);
    exit(published && !error ? EXIT_SUCCESS : EXIT_FAILURE);
}

static NSData *encodePNG(CGImageRef image) {
    NSMutableData *png = [NSMutableData data];
    CGImageDestinationRef dst = CGImageDestinationCreateWithData(
        (__bridge CFMutableDataRef)png, CFSTR("public.png"), 1, NULL);
    if (!dst) return nil;
    CGImageDestinationAddImage(dst, image, NULL);
    BOOL ok = CGImageDestinationFinalize(dst);
    CFRelease(dst);
    return ok ? png : nil;
}

static void capture(void) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        finish(@"timeout", nil);
    });
    NSString *error = captureError();
    if (error) finish(error, nil);
    [SCShareableContent getShareableContentExcludingDesktopWindows:NO onScreenWindowsOnly:YES
        completionHandler:^(SCShareableContent *content, NSError *failure) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (failure || !content) finish(@"content_unavailable", nil);
            SCDisplay *display = nil;
            for (SCDisplay *candidate in content.displays) {
                if (candidate.displayID == mainDisplay) { display = candidate; break; }
            }
            if (!display) finish(@"display_unavailable", nil);
            SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:display excludingWindows:@[]];
            SCStreamConfiguration *config = [SCStreamConfiguration new];
            config.width = CGDisplayPixelsWide(mainDisplay);
            config.height = CGDisplayPixelsHigh(mainDisplay);
            config.capturesAudio = NO;
            NSString *state = captureError();
            if (state) finish(state, nil);
            [SCScreenshotManager captureImageWithFilter:filter configuration:config
                completionHandler:^(CGImageRef image, NSError *failure) {
                BOOL failed = failure != nil || image == NULL;
                NSData *png = failed ? nil : encodePNG(image);
                dispatch_async(dispatch_get_main_queue(), ^{
                    finish(failed ? @"capture_failed" : nil, png);
                });
            }];
        });
    }];
}

static void showAuthorization(void) {
    if (sessionError()) return;
    BOOL granted = CGPreflightScreenCaptureAccess();
    NSAlert *alert = [NSAlert new];
    alert.messageText = granted ? @"已允许测试截图" : @"允许 TB710FU 测试截图？";
    alert.informativeText = granted ? @"本次打开不会截图。" :
        @"授权后，同一用户可通过 SSH 按需获取已解锁主屏的单张截图。请在系统设置的“隐私与安全性”中确认屏幕录制权限。本次打开不会截图。";
    [alert addButtonWithTitle:granted ? @"关闭" : @"取消"];
    if (!granted) [alert addButtonWithTitle:@"请求系统授权"];
    [NSApp activate];
    if ([alert runModal] == NSAlertSecondButtonReturn && !granted && !sessionError())
        CGRequestScreenCaptureAccess();
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (!getuid() || getuid() != geteuid()) return EXIT_FAILURE;
        if (argc != 1) {
            if (argc != 3 || strcmp(argv[1], "--capture")) return EXIT_FAILURE;
            requestDir = openRequest(argv[2]);
            if (requestDir < 0) return EXIT_FAILURE;
            requestID = [NSString stringWithUTF8String:argv[2]];
        }
        [NSApplication sharedApplication];
        mainDisplay = CGMainDisplayID();
        dispatch_async(dispatch_get_main_queue(), ^{
            if (requestID) capture();
            else { showAuthorization(); [NSApp terminate:nil]; }
        });
        [NSApp run];
    }
    return EXIT_SUCCESS;
}
