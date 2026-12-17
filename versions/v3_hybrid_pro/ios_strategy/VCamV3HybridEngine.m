#import "VCamV3HybridEngine.h"
#import <string.h>
#import <sys/clonefile.h>
#import <sys/stat.h>

@implementation VCamV3HybridEngine

+ (BOOL)cloneOrCopyFileAtPath:(NSString *)srcPath toPath:(NSString *)dstPath {
    NSFileManager *fm = [NSFileManager defaultManager];
    [fm removeItemAtPath:dstPath error:nil];
    if (clonefile(srcPath.fileSystemRepresentation, dstPath.fileSystemRepresentation, 0) == 0) {
        chmod(dstPath.fileSystemRepresentation, 0666);
        return YES;
    }
    BOOL ok = [fm copyItemAtPath:srcPath toPath:dstPath error:nil];
    if (ok) {
        chmod(dstPath.fileSystemRepresentation, 0666);
    }
    return ok;
}

+ (BOOL)shouldAllowCaptureAdvanceWithLastMs:(NSTimeInterval)lastTimestampMs
                                      nowMs:(NSTimeInterval)nowMs
                                 debounceMs:(NSInteger)debounceMs {
    if (debounceMs <= 0 || lastTimestampMs <= 0) {
        return YES;
    }
    return (nowMs - lastTimestampMs) >= (NSTimeInterval)debounceMs;
}

+ (nullable CMSampleBufferRef)createSilentAudioSampleBufferFrom:(CMSampleBufferRef)orig {
    if (!orig) return NULL;
    CMItemCount numSamples = CMSampleBufferGetNumSamples(orig);
    CMFormatDescriptionRef fmt = CMSampleBufferGetFormatDescription(orig);
    if (!fmt || numSamples <= 0) return NULL;

    size_t bufSize = 0;
    CMBlockBufferRef origBlock = CMSampleBufferGetDataBuffer(orig);
    if (!origBlock) return NULL;
    bufSize = CMBlockBufferGetDataLength(origBlock);
    if (bufSize == 0) return NULL;

    CMBlockBufferRef silentBlock = NULL;
    if (CMBlockBufferCreateWithMemoryBlock(kCFAllocatorDefault, NULL, bufSize, kCFAllocatorDefault, NULL, 0, bufSize, kCMBlockBufferAssureMemoryNowFlag, &silentBlock) != noErr || !silentBlock) {
        return NULL;
    }
    CMBlockBufferFillDataBytes(0, silentBlock, 0, bufSize);

    CMSampleTimingInfo timing = kCMTimingInfoInvalid;
    CMSampleBufferGetSampleTimingInfo(orig, 0, &timing);
    size_t sampleSize = bufSize / (size_t)numSamples;

    CMSampleBufferRef outSB = NULL;
    CMSampleBufferCreateReady(kCFAllocatorDefault, silentBlock, fmt, numSamples, 1, &timing, 1, &sampleSize, &outSB);
    CFRelease(silentBlock);
    return outSB;
}

@end
