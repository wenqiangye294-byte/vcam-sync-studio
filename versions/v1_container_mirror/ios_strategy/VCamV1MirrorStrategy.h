#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface VCamV1MirrorStrategy : NSObject

+ (NSArray<NSString *> *)copyMasterDirectory:(NSString *)masterDir
                         toTargetContainers:(NSArray<NSString *> *)containerRoots
                                  filenames:(NSArray<NSString *> *)filenames
                                      error:(NSError *_Nullable *_Nullable)error;

@end

NS_ASSUME_NONNULL_END
