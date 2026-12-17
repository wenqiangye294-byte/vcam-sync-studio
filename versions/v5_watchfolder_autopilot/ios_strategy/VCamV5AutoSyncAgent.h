#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface VCamV5AutoSyncAgent : NSObject

+ (BOOL)shouldAutoActivateIncomingManifest:(NSDictionary *)manifest
                         previousProductID:(nullable NSString *)prevProductID;

@end

NS_ASSUME_NONNULL_END
