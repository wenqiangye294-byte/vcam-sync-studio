#import "VCamV1MirrorStrategy.h"
#import <notify.h>
#import <sys/stat.h>

@implementation VCamV1MirrorStrategy

+ (NSArray<NSString *> *)copyMasterDirectory:(NSString *)masterDir
                         toTargetContainers:(NSArray<NSString *> *)containerRoots
                                  filenames:(NSArray<NSString *> *)filenames
                                      error:(NSError **)error {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSMutableArray<NSString *> *updated = [NSMutableArray array];

    for (NSString *container in containerRoots) {
        NSString *dstRoot = [container stringByAppendingPathComponent:@"Library/Caches/VCamSync"];
        NSString *dstMedia = [dstRoot stringByAppendingPathComponent:@"media"];
        if (![fm createDirectoryAtPath:dstMedia withIntermediateDirectories:YES attributes:nil error:error]) {
            continue;
        }
        chmod(dstRoot.fileSystemRepresentation, 0777);
        chmod(dstMedia.fileSystemRepresentation, 0777);

        for (NSString *fn in filenames) {
            NSString *src = [[masterDir stringByAppendingPathComponent:@"media"] stringByAppendingPathComponent:fn];
            NSString *dst = [dstMedia stringByAppendingPathComponent:fn];
            if (![fm fileExistsAtPath:src]) continue;
            [fm removeItemAtPath:dst error:nil];
            [fm copyItemAtPath:src toPath:dst error:nil];
            chmod(dst.fileSystemRepresentation, 0666);
        }
        [updated addObject:container];
    }

    notify_post("com.vcamsync.queueDidUpdate");
    return updated;
}

@end
