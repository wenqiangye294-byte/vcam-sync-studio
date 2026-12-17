#import <Foundation/Foundation.h>
#import <CoreMedia/CoreMedia.h>

NS_ASSUME_NONNULL_BEGIN

@interface VCamV3HybridEngine : NSObject

+ (BOOL)cloneOrCopyFileAtPath:(NSString *)srcPath toPath:(NSString *)dstPath;
+ (BOOL)shouldAllowCaptureAdvanceWithLastMs:(NSTimeInterval)lastTimestampMs
                                      nowMs:(NSTimeInterval)nowMs
                                 debounceMs:(NSInteger)debounceMs;
+ (nullable CMSampleBufferRef)createSilentAudioSampleBufferFrom:(CMSampleBufferRef)orig CF_RETURNS_RETAINED;

@end

NS_ASSUME_NONNULL_END
